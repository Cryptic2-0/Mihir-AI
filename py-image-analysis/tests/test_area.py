"""The area search: a dealer number and a radius, over fakes.

No database and no model, by construction. The three collaborators are injected
-- a visit table, a URL log and a vector store -- because the point of most of
these tests is *what the search does not do*: it must not embed anything, must
not fetch a vector it was not asked for, and must not rank a candidate whose
photograph the corpus does not hold.

The fake vector store counts its reads for exactly that reason. A regression
that quietly re-embedded an already-ingested image would still return the right
list; the only thing that would show it is that the search asked for something
it should not have.
"""
import math

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.budget import expected_image_cost
from app.core.dealer_area import (
    AREA_SORTS,
    AreaSearchError,
    list_references,
    plan_area,
    search_area,
)
from app.core.geo import haversine_m
from app.core.visit_db import DealerOption, DealerType, VisitDetail, median_fix
from app.main import create_app

# One dealer, in Kolkata, and a handful of visits around it.
CENTRE_LAT, CENTRE_LON = 22.572600, 88.363900


def _shift(lat, lon, north_m=0.0, east_m=0.0):
    """A point `north_m`/`east_m` from another, to about a metre."""
    dlat = north_m / 111_320.0
    dlon = east_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def visit(url, lat=None, lon=None, dealer="D1", user="U1", date="2026-08-01"):
    return VisitDetail(
        source_url=url,
        visit_date=date,
        entry_timestamp=f"{date} 10:00:00",
        latitude=lat,
        longitude=lon,
        dealer_id=dealer,
        post_user=user,
        location="Kolkata",
    )


class FakeVisits:
    """`dealerhistory`, as the two reads the area search makes."""

    def __init__(self, by_dealer, everything):
        self.by_dealer = by_dealer
        self.everything = everything
        self.box_calls = []

    def fixes_for_dealer(self, dealer_id, limit=0):
        found = list(self.by_dealer.get(dealer_id, []))
        return found[:limit] if limit else found

    def visits_in_box(self, min_lat, max_lat, min_lon, max_lon, limit=0):
        self.box_calls.append((min_lat, max_lat, min_lon, max_lon, limit))
        found = [
            row
            for row in self.everything
            if row.has_fix
            and min_lat <= row.latitude <= max_lat
            and min_lon <= row.longitude <= max_lon
        ]
        return found[:limit] if limit else found


class FakeUrls:
    """`image_urls`, as the one lookup the area search makes."""

    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = 0

    def image_ids_for_urls(self, urls):
        self.calls += 1
        return {url: self.mapping[url] for url in urls if url in self.mapping}


class FakeVectors:
    """`image_vectors`, counting what was asked for.

    `asked` is the assertion most of these tests actually make: the search reads
    stored vectors and nothing else, so an id in here that was never ingested is
    a bug and an id absent from here must not be replaced by an embedding call.
    """

    def __init__(self, vectors):
        self.vectors = vectors
        self.asked = []

    def get_vectors(self, doc_ids):
        wanted = [str(doc_id) for doc_id in doc_ids]
        self.asked.append(list(wanted))
        return {key: list(self.vectors[key]) for key in wanted if key in self.vectors}


def unit(*values):
    """A vector scaled to length 1, so a dot product IS the cosine."""
    total = math.sqrt(sum(value * value for value in values))
    return [value / total for value in values]


@pytest.fixture
def world():
    """One dealer with three visits, and two neighbours' visits nearby.

    Distances are chosen so the 500m circle takes `near` and `neighbour` and
    leaves `far` out -- and `outside_box` is far enough that the bounding box
    never selects it at all.
    """
    reference = visit("s3://ref.jpg", CENTRE_LAT, CENTRE_LON)
    second_lat, second_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=20)
    second = visit("s3://second.jpg", second_lat, second_lon)
    third_lat, third_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=-30)
    third = visit("s3://third.jpg", third_lat, third_lon)

    near_lat, near_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=120)
    near = visit("s3://near.jpg", near_lat, near_lon, dealer="D2", user="U2")
    neighbour_lat, neighbour_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=300)
    neighbour = visit("s3://neighbour.jpg", neighbour_lat, neighbour_lon, dealer="D3", user="U3")
    far_lat, far_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=900)
    far = visit("s3://far.jpg", far_lat, far_lon, dealer="D4", user="U4")
    outside_lat, outside_lon = _shift(CENTRE_LAT, CENTRE_LON, north_m=40_000)
    outside = visit("s3://outside.jpg", outside_lat, outside_lon, dealer="D5", user="U5")

    visits = FakeVisits(
        by_dealer={"D1": [reference, second, third]},
        everything=[reference, second, third, near, neighbour, far, outside],
    )
    urls = FakeUrls(
        {
            "s3://ref.jpg": "img-ref",
            "s3://second.jpg": "img-second",
            "s3://third.jpg": "img-third",
            "s3://near.jpg": "img-near",
            "s3://neighbour.jpg": "img-neighbour",
            "s3://far.jpg": "img-far",
            # s3://outside.jpg is deliberately absent from the corpus.
        }
    )
    vectors = FakeVectors(
        {
            "img-ref": unit(1.0, 0.0, 0.0),
            "img-second": unit(1.0, 0.0, 0.0),          # identical direction
            "img-third": unit(0.2, 1.0, 0.0),
            "img-near": unit(0.95, 0.31, 0.0),          # very close to the reference
            "img-neighbour": unit(0.6, 0.8, 0.0),
            # img-far has a row in image_urls but no vector of its own.
        }
    )
    return visits, urls, vectors


def run(world, **kwargs):
    visits, urls, vectors = world
    return search_area(
        kwargs.pop("dealer_id", "D1"),
        kwargs.pop("radius_m", 500),
        kwargs.pop("top_k", 5),
        visit_db=visits,
        url_store=urls,
        vector_store=vectors,
        settings=Settings(),
        **kwargs,
    )


# --- the centre ----------------------------------------------------------------


def test_median_fix_ignores_one_bad_handset():
    """The reason it is a median. One fix in the Bay of Bengal drags a mean
    across the district; the median does not move."""
    rows = [
        visit("a", 22.5726, 88.3639),
        visit("b", 22.5727, 88.3640),
        visit("c", 22.5728, 88.3641),
        visit("d", 19.0000, 85.0000),
    ]
    lat, lon = median_fix(rows)
    assert lat == pytest.approx(22.57270, abs=1e-4)
    assert lon == pytest.approx(88.36400, abs=1e-4)


def test_median_fix_skips_rows_with_no_fix():
    rows = [visit("a"), visit("b", 22.5, 88.3), visit("c")]
    assert median_fix(rows) == (22.5, 88.3)


def test_median_fix_of_nothing_is_none():
    assert median_fix([visit("a"), visit("b")]) is None


def test_the_centre_is_the_median_of_the_dealers_own_fixes(world):
    report = run(world)
    assert report.centre_source == "median"
    assert report.latitude == pytest.approx(CENTRE_LAT, abs=1e-4)
    assert report.dealer_visits == 3
    assert report.dealer_fixes == 3


def test_typed_coordinates_override_the_median(world):
    report = run(world, latitude=22.6, longitude=88.4)
    assert report.centre_source == "manual"
    assert (report.latitude, report.longitude) == (22.6, 88.4)


def test_a_dealer_with_no_fix_at_all_says_so(world):
    visits, urls, vectors = world
    visits.by_dealer["D9"] = [visit("s3://ref.jpg"), visit("s3://second.jpg")]
    with pytest.raises(AreaSearchError, match="not one carries a usable GPS fix"):
        run(world, dealer_id="D9")


def test_a_dealer_with_no_visits_says_so(world):
    with pytest.raises(AreaSearchError, match="No visit in"):
        run(world, dealer_id="nobody")


# --- the circle ----------------------------------------------------------------


def test_the_exact_distance_trims_the_box(world):
    """A bounding box over-selects by about 27% at the corners; every one of
    those rows is outside the radius the reviewer asked for."""
    report = run(world, radius_m=500)
    inside = {match.visit.source_url for match in report.matches}
    assert "s3://near.jpg" in inside
    assert "s3://neighbour.jpg" in inside
    # 900m out, selected by the box in one axis, dropped by the haversine.
    assert "s3://far.jpg" not in inside
    assert report.in_box >= report.in_radius


def test_nothing_outside_the_box_is_even_considered(world):
    report = run(world, radius_m=500)
    assert "s3://outside.jpg" not in {match.visit.source_url for match in report.matches}


def test_a_wider_radius_takes_more_in(world):
    narrow = run(world, radius_m=200)
    wide = run(world, radius_m=1000)
    assert wide.in_radius > narrow.in_radius


def test_the_reported_distance_is_the_haversine(world):
    report = run(world, radius_m=500)
    found = next(m for m in report.matches if m.visit.source_url == "s3://neighbour.jpg")
    expected = haversine_m(
        report.latitude, report.longitude, found.visit.latitude, found.visit.longitude
    )
    assert found.distance_m == pytest.approx(expected, abs=0.5)


def test_a_radius_beyond_the_ceiling_is_refused(world):
    with pytest.raises(AreaSearchError, match="AREA_MAX_RADIUS_M"):
        run(world, radius_m=Settings().area_max_radius_m + 1)


def test_a_radius_of_zero_is_refused(world):
    with pytest.raises(AreaSearchError, match="more than zero"):
        run(world, radius_m=0)


# --- the ranking ---------------------------------------------------------------


def test_the_closest_match_leads(world):
    report = run(world, radius_m=500, top_k=5)
    scores = [match.score for match in report.matches]
    assert scores == sorted(scores, reverse=True)
    # img-second is the same direction as the reference: a perfect 1.0.
    assert report.matches[0].score == pytest.approx(1.0, abs=1e-6)


def test_top_k_bounds_what_comes_back(world):
    report = run(world, radius_m=1000, top_k=2)
    assert len(report.matches) == 2


def test_the_sort_report_says_what_it_measured(world):
    report = run(world, radius_m=500, top_k=3)
    assert report.sort["algorithm"] == "radix"
    assert report.sort["agrees_with_heapq"] is True
    assert report.sort["items"] == report.scored
    assert report.sort["radix_ms"] >= 0
    assert report.sort["heapq_ms"] >= 0


def test_every_step_is_timed(world):
    report = run(world, radius_m=500)
    assert set(report.timings_ms) == {"dealer_scan", "reference", "box_scan", "vectors", "rank"}


# --- the ordering ---------------------------------------------------------------
#
# The same circle answers three questions, and `top_k` is applied after the
# ordering -- so "the nearest 10" and "the 10 most alike" are different rows, not
# the same rows shuffled. What these test is that the order is the one asked for
# and that nothing else about the search changes with it.


def test_the_default_ordering_is_by_score(world):
    report = run(world, radius_m=500)
    assert report.sort_by == "score"
    assert report.sort["sort_by"] == "score"
    assert report.sort["tiebreak"] == "distance ascending"


def test_ordering_by_distance_puts_the_nearest_first(world):
    report = run(world, radius_m=500, top_k=5, sort_by="distance")
    distances = [match.distance_m for match in report.matches]
    assert distances == sorted(distances)
    # The reference is at the centre of its own circle, so it leads.
    assert report.matches[0].visit.source_url == "s3://ref.jpg"


def test_ordering_by_distance_is_not_the_ordering_by_score(world):
    """`s3://near.jpg` is 120 m out and scores well; `s3://third.jpg` is 30 m out
    and scores badly. Whichever leads says which question was asked."""
    by_score = run(world, radius_m=500, top_k=5, sort_by="score")
    by_distance = run(world, radius_m=500, top_k=5, sort_by="distance")
    assert [m.visit.source_url for m in by_score.matches] != [
        m.visit.source_url for m in by_distance.matches
    ]


def test_ordering_by_distance_breaks_a_tie_on_the_score(world):
    """Two rows at the same metre are ordered by which looks more like the
    reference, rather than by whatever order MySQL returned them in."""
    visits, urls, vectors = world
    alike_lat, alike_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=200)
    visits.everything.append(visit("s3://twinA.jpg", alike_lat, alike_lon, dealer="D7"))
    visits.everything.append(visit("s3://twinB.jpg", alike_lat, alike_lon, dealer="D8"))
    urls.mapping["s3://twinA.jpg"] = "img-twinA"
    urls.mapping["s3://twinB.jpg"] = "img-twinB"
    vectors.vectors["img-twinA"] = unit(0.3, 1.0, 0.0)
    vectors.vectors["img-twinB"] = unit(0.99, 0.14, 0.0)

    report = run(world, radius_m=500, top_k=10, sort_by="distance")
    order = [match.visit.source_url for match in report.matches]
    assert order.index("s3://twinB.jpg") < order.index("s3://twinA.jpg")


def test_ordering_by_recent_puts_the_newest_visit_first(world):
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    visits.everything.append(
        visit("s3://newest.jpg", stray_lat, stray_lon, dealer="D6", date="2026-08-18")
    )
    urls.mapping["s3://newest.jpg"] = "img-newest"
    vectors.vectors["img-newest"] = unit(0.1, 1.0, 0.0)

    report = run(world, radius_m=500, top_k=10, sort_by="recent")
    assert report.matches[0].visit.source_url == "s3://newest.jpg"
    dates = [match.visit.visit_date for match in report.matches]
    assert dates == sorted(dates, reverse=True)


def test_ordering_by_oldest_reverses_recent(world):
    """The same field read from the other end: where a reused photograph first
    appeared is a different question from whether it is still happening."""
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    visits.everything.append(
        visit("s3://oldest.jpg", stray_lat, stray_lon, dealer="D6", date="2019-01-04")
    )
    urls.mapping["s3://oldest.jpg"] = "img-oldest"
    vectors.vectors["img-oldest"] = unit(0.1, 1.0, 0.0)

    report = run(world, radius_m=500, top_k=10, sort_by="oldest")
    assert report.matches[0].visit.source_url == "s3://oldest.jpg"
    dates = [match.visit.visit_date for match in report.matches]
    assert dates == sorted(dates)

    newest_first = run(world, radius_m=500, top_k=10, sort_by="recent")
    assert newest_first.matches[0].visit.source_url != "s3://oldest.jpg"


def test_an_undated_visit_sorts_last_under_oldest_too(world):
    """It takes the bottom of *both* directions. Inverting the recency key would
    float a blank column to the head of the oldest-first list and dress it as a
    finding."""
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    undated = visit("s3://undated.jpg", stray_lat, stray_lon, dealer="D6")
    undated.visit_date = None
    undated.entry_timestamp = None
    visits.everything.append(undated)
    urls.mapping["s3://undated.jpg"] = "img-undated"
    vectors.vectors["img-undated"] = unit(1.0, 0.0, 0.0)

    report = run(world, radius_m=500, top_k=10, sort_by="oldest")
    assert report.matches[-1].visit.source_url == "s3://undated.jpg"


def test_an_undated_visit_sorts_last_under_recent(world):
    """A visit nobody dated is not a recent one -- the same floor an unknown
    distance takes."""
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    undated = visit("s3://undated.jpg", stray_lat, stray_lon, dealer="D6")
    undated.visit_date = None
    undated.entry_timestamp = None
    visits.everything.append(undated)
    urls.mapping["s3://undated.jpg"] = "img-undated"
    vectors.vectors["img-undated"] = unit(1.0, 0.0, 0.0)  # a perfect score, and still last

    report = run(world, radius_m=500, top_k=10, sort_by="recent")
    assert report.matches[-1].visit.source_url == "s3://undated.jpg"


def test_the_ordering_ranks_the_same_candidates(world):
    """It is a ranking choice, not a filter. Every ordering ranks exactly what
    the corpus holds a vector for, and none of them changes the counts."""
    reports = [run(world, radius_m=500, top_k=50, sort_by=order) for order in AREA_SORTS]
    seen = [{match.image_id for match in report.matches} for report in reports]
    assert all(found == seen[0] for found in seen)
    assert {report.scored for report in reports} == {reports[0].scored}
    assert {report.not_indexed for report in reports} == {reports[0].not_indexed}


def test_every_ordering_agrees_with_the_reference_selection(world):
    """The radix check, run for each ordering rather than only the default: a
    packed key that is wrong for one half is a plausible list in the wrong
    order. Driven off `AREA_SORTS`, so a new ordering cannot be added without
    this checking it."""
    for order in AREA_SORTS:
        report = run(world, radius_m=1000, top_k=4, sort_by=order)
        assert report.sort["agrees_with_heapq"] is True
        assert report.sort["sort_by"] == order


def test_an_unknown_ordering_is_refused_before_anything_is_read(world):
    """Eight seconds of `dealerhistory` is a lot to spend discovering a typo."""
    visits, urls, vectors = world
    with pytest.raises(AreaSearchError, match="not an ordering"):
        run(world, sort_by="cheapest")
    assert visits.box_calls == []


def test_the_message_reports_the_best_score_not_the_first_row(world):
    """Under any ordering but `score` the leading row is the nearest or the
    newest, and calling its similarity "the closest" would be false."""
    by_distance = run(world, radius_m=500, top_k=5, sort_by="distance")
    best = max(c.score for c in by_distance.candidates if c.indexed)
    assert f"{best:.4f}" in by_distance.message
    assert "nearest first" in by_distance.message


# --- what it must NOT do -------------------------------------------------------


def test_nothing_is_embedded(world):
    """The whole economics of this screen. Every vector compared is one the
    corpus already holds, so the fake store is the only source of vectors and
    no embedding client is touched at all."""
    visits, urls, vectors = world
    report = run(world, radius_m=500)
    asked = {doc_id for call in vectors.asked for doc_id in call}
    # Only ids that are actually in image_urls were ever asked for...
    assert asked <= set(urls.mapping.values())
    # ...and the un-ingested link was never turned into one.
    assert "s3://outside.jpg" not in asked
    assert report.scored > 0


def test_an_indexed_link_with_no_stored_vector_is_not_ranked(world):
    """`img-far` has a row in `image_urls` and no row in `image_vectors`. It is
    counted, not scored, and above all not re-derived."""
    report = run(world, radius_m=1000)
    ranked = {match.image_id for match in report.matches}
    assert "img-far" not in ranked
    assert report.not_indexed >= 1


def test_a_link_that_was_never_ingested_is_counted_not_ranked(world):
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    visits.everything.append(visit("s3://stray.jpg", stray_lat, stray_lon, dealer="D6"))
    report = run(world, radius_m=500)
    assert "s3://stray.jpg" not in {match.visit.source_url for match in report.matches}
    assert report.not_indexed >= 1
    assert report.in_radius == report.scored + report.not_indexed


def test_the_vector_store_is_read_once_per_step(world):
    """One query for the reference and one for the candidates -- not one per
    candidate. The batch form exists precisely so a hundred-row circle is two
    round trips rather than a hundred and one."""
    visits, urls, vectors = world
    run(world, radius_m=1000)
    assert len(vectors.asked) == 2


# --- the reference -------------------------------------------------------------


def test_the_reference_is_the_dealers_most_recent_indexed_visit(world):
    report = run(world)
    assert report.reference_url == "s3://ref.jpg"
    assert report.reference_image_id == "img-ref"


def test_the_reference_found_inside_its_own_circle_is_labelled(world):
    report = run(world, radius_m=500, top_k=10)
    found = next(m for m in report.matches if m.visit.source_url == "s3://ref.jpg")
    assert found.is_reference is True
    assert found.same_image is True


def test_a_pinned_reference_is_used(world):
    report = run(world, reference_url="s3://third.jpg")
    assert report.reference_image_id == "img-third"
    # Scored against a different vector, so a different candidate leads.
    assert report.matches[0].visit.source_url == "s3://third.jpg"


def test_a_pinned_reference_that_is_not_this_dealers_is_refused(world):
    """Another dealer's photograph is a mistake, not a choice. It stays a
    refusal whether or not the search is allowed to ingest."""
    with pytest.raises(AreaSearchError, match="not a visit of dealer"):
        run(world, reference_url="s3://near.jpg")
    visits, urls, vectors = world
    with pytest.raises(AreaSearchError, match="not a visit of dealer"):
        plan_area(
            "D1", 500, 5, reference_url="s3://near.jpg", allow_embed=True,
            visit_db=visits, url_store=urls, vector_store=vectors, settings=Settings(),
        )


def test_a_pinned_reference_this_dealer_has_not_ingested_becomes_a_plan(world):
    """The reviewer picked it off the list this service drew, so "that one has no
    vector yet" is a quotation and not a rejection -- and it leads the list of
    what would be ingested, because nothing can be scored until it exists."""
    visits, urls, vectors = world
    urls.mapping.pop("s3://third.jpg")
    report = plan_area(
        "D1", 500, 5, reference_url="s3://third.jpg", allow_embed=True,
        visit_db=visits, url_store=urls, vector_store=vectors, settings=Settings(),
    )
    assert report.reference_url == "s3://third.jpg"
    assert report.reference_vector is None
    assert report.missing_links[0] == "s3://third.jpg"


def test_a_pinned_reference_that_is_not_ingested_is_still_refused_without_allow_embed(world):
    """The search cannot ingest, so it cannot use it, and says which of the two
    reasons applies rather than one message for both."""
    visits, urls, vectors = world
    urls.mapping.pop("s3://third.jpg")
    with pytest.raises(AreaSearchError, match="never been ingested"):
        run(world, reference_url="s3://third.jpg")


def test_the_pinned_reference_outranks_the_newest_link(world):
    """`s3://ref.jpg` is newer, and would be the reference of last resort. The
    named one wins: deriving a different photograph and comparing the area
    against it would answer a question nobody asked."""
    visits, urls, vectors = world
    for link in ("s3://ref.jpg", "s3://second.jpg", "s3://third.jpg"):
        urls.mapping.pop(link)
    report = plan_area(
        "D1", 500, 5, reference_url="s3://third.jpg", allow_embed=True,
        visit_db=visits, url_store=urls, vector_store=vectors, settings=Settings(),
    )
    assert report.reference_candidate_url == "s3://third.jpg"
    assert report.missing_links[0] == "s3://third.jpg"


def test_a_dealer_with_nothing_ingested_says_so(world):
    visits, urls, vectors = world
    for link in ("s3://ref.jpg", "s3://second.jpg", "s3://third.jpg"):
        urls.mapping.pop(link)
    with pytest.raises(AreaSearchError, match="has been indexed"):
        run(world)


def test_a_reference_with_no_stored_vector_says_so(world):
    visits, urls, vectors = world
    vectors.vectors.pop("img-ref")
    with pytest.raises(AreaSearchError, match="no vector for it is in `image_vectors`"):
        run(world)


# --- the route -----------------------------------------------------------------


@pytest.fixture
def area_client(world, monkeypatch):
    """The endpoint, with the search's collaborators swapped for the fakes.

    Two seams now, not one: the endpoint plans and ranks as separate steps so
    that the step between them -- the one that spends money -- can be skipped.
    `score_candidates` re-reads the mirror after embedding, so it needs the
    fakes injected too.
    """
    visits, urls, vectors = world
    import app.api.v1.endpoints.area as endpoint

    real_plan = endpoint.plan_area
    real_score = endpoint.score_candidates

    def patched_plan(dealer_id, radius_m, top_k, **kwargs):
        return real_plan(
            dealer_id,
            radius_m,
            top_k,
            visit_db=visits,
            url_store=urls,
            vector_store=vectors,
            settings=Settings(),
            **kwargs,
        )

    def patched_score(report, **kwargs):
        return real_score(report, url_store=urls, vector_store=vectors)

    monkeypatch.setattr(endpoint, "plan_area", patched_plan)
    monkeypatch.setattr(endpoint, "score_candidates", patched_score)
    with TestClient(create_app()) as client:
        yield client


def test_the_route_answers(area_client):
    response = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "top_k": 3}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["dealer_id"] == "D1"
    assert body["centre_source"] == "median"
    assert len(body["matches"]) == 3
    assert body["matches"][0]["score"] == pytest.approx(1.0, abs=1e-6)
    assert body["matches"][0]["indexed"] is True
    assert body["sort"]["agrees_with_heapq"] is True
    assert body["message"]


def test_the_route_carries_the_visit_onto_every_match(area_client):
    body = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "top_k": 5}
    ).json()
    for match in body["matches"]:
        assert match["visit"]["source_url"] == match["source_url"]
        assert match["visit"]["dealer_id"]


def test_half_a_coordinate_is_a_400(area_client):
    response = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "latitude": 22.5}
    )
    assert response.status_code == 400
    assert "half a coordinate" in response.json()["detail"]


def test_an_unknown_dealer_is_a_400_with_a_reason(area_client):
    response = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "nobody", "radius_m": 500}
    )
    assert response.status_code == 400
    assert "No visit in" in response.json()["detail"]


def test_a_blank_dealer_is_a_400(area_client):
    response = area_client.post("/api/v1/area/search", data={"dealer_id": "   "})
    assert response.status_code == 400


def test_the_route_orders_by_what_was_asked_for(area_client):
    body = area_client.post(
        "/api/v1/area/search",
        data={"dealer_id": "D1", "radius_m": 500, "top_k": 5, "sort_by": "distance"},
    ).json()
    assert body["sort_by"] == "distance"
    assert body["sort"]["sort_by"] == "distance"
    distances = [match["distance_m"] for match in body["matches"]]
    assert distances == sorted(distances)


def test_the_route_defaults_to_ordering_by_score(area_client):
    body = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "top_k": 5}
    ).json()
    assert body["sort_by"] == "score"
    scores = [match["score"] for match in body["matches"]]
    assert scores == sorted(scores, reverse=True)


def test_an_unknown_ordering_is_a_400_that_lists_the_real_ones(area_client):
    response = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "sort_by": "cheapest"}
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "not an ordering" in detail
    for order in ("score", "distance", "recent"):
        assert order in detail


# --- the plan ------------------------------------------------------------------
#
# The circle is far bigger than the screen suggests -- measured against live
# `dealerhistory`, a median dealer has 17 links inside 200m but the 90th
# percentile has 289 and the busiest have thousands, against a corpus overlap of
# nearly nothing. So the count and the price come back before anything is spent,
# and `embed_missing` is what approves them.


def test_the_plan_counts_what_is_missing_and_prices_it(world):
    """`s3://stray.jpg` is inside the circle and in neither table."""
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    visits.everything.append(visit("s3://stray.jpg", stray_lat, stray_lon, dealer="D6"))
    report = plan_area(
        "D1", 500, 5, visit_db=visits, url_store=urls, vector_store=vectors, settings=Settings()
    )
    assert "s3://stray.jpg" in report.missing_links
    assert report.need_embed == len(report.missing_links)
    assert report.estimated_cost_usd > 0


def test_the_plan_prices_at_the_full_ingest_rate(world, monkeypatch):
    """The vision probe included, because `embed_missing` runs it.

    The cheap path would write a vector with no scene record behind it, and
    every other screen in this service reads one -- so the quote has to be for
    the ingest that actually happens, twenty-four times the vector-only price.
    """
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    visits.everything.append(visit("s3://stray.jpg", stray_lat, stray_lon, dealer="D6"))
    # Pinned to a Gemini vision model: the twenty-four-fold gap is Gemini's. The
    # default is Claude now, whose probe costs about a fifth as much.
    import app.core.dealer_area as module

    settings = Settings(gemini_vision_model="gemini-2.5-flash")
    # The quote reads the configured settings itself, not the ones passed in.
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    report = plan_area(
        "D1", 500, 5, visit_db=visits, url_store=urls, vector_store=vectors, settings=settings
    )
    per_image = report.estimated_cost_usd / report.need_embed
    assert per_image == pytest.approx(expected_image_cost(settings, with_scene=True), rel=1e-6)
    assert per_image > expected_image_cost(settings, with_scene=False) * 10


def test_the_plan_prices_the_path_the_install_will_actually_run(monkeypatch):
    """An install with no vision client must not be quoted for a vision call.

    The quote and the run read one flag -- `SCENE_ANALYSIS_ENABLED` -- so they
    cannot disagree about what is being approved.
    """
    import app.core.dealer_area as module

    settings = Settings(scene_analysis_enabled=False)
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    assert module._per_image_cost() == pytest.approx(
        expected_image_cost(settings, with_scene=False), rel=1e-6
    )


def test_the_plan_embeds_nothing(world):
    """It is a quotation. The vector store is read, never written, and no
    embedding client is reachable from here at all."""
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    visits.everything.append(visit("s3://stray.jpg", stray_lat, stray_lon, dealer="D6"))
    report = plan_area(
        "D1", 500, 5, visit_db=visits, url_store=urls, vector_store=vectors, settings=Settings()
    )
    assert report.embedded == 0
    assert report.spent_usd == 0.0
    assert not hasattr(vectors, "upserted")


def test_a_circle_the_corpus_already_holds_needs_no_embedding(world):
    report = plan_area(
        "D1", 500, 5, visit_db=visits_of(world), url_store=world[1], vector_store=world[2],
        settings=Settings(),
    )
    assert report.need_embed == 0
    assert report.estimated_cost_usd == 0.0
    assert report.missing_links == []


def visits_of(world):
    return world[0]


def test_the_reference_leads_the_list_when_it_is_the_missing_one(world):
    """Nothing in the circle can be scored until the thing it is scored against
    exists, so it is embedded first."""
    visits, urls, vectors = world
    vectors.vectors.pop("img-ref")
    vectors.vectors.pop("img-second")
    vectors.vectors.pop("img-third")
    report = plan_area(
        "D1", 500, 5, allow_embed=True, visit_db=visits, url_store=urls,
        vector_store=vectors, settings=Settings(),
    )
    assert report.missing_links[0] == "s3://ref.jpg"
    assert report.reference_vector is None


def test_without_allow_embed_a_vectorless_reference_is_still_refused(world):
    """The old behaviour, unchanged: a search that cannot embed and has no
    reference has nothing to offer, and says so rather than returning nothing."""
    visits, urls, vectors = world
    vectors.vectors.pop("img-ref")
    with pytest.raises(AreaSearchError, match="no vector for it is in `image_vectors`"):
        run(world)


def test_allow_embed_turns_a_never_ingested_dealer_into_a_plan(world):
    visits, urls, vectors = world
    for link in ("s3://ref.jpg", "s3://second.jpg", "s3://third.jpg"):
        urls.mapping.pop(link)
    report = plan_area(
        "D1", 500, 5, allow_embed=True, visit_db=visits, url_store=urls,
        vector_store=vectors, settings=Settings(),
    )
    assert report.reference_candidate_url == "s3://ref.jpg"
    assert report.missing_links[0] == "s3://ref.jpg"


# --- the step that spends --------------------------------------------------------
#
# It is a full ingest -- vector, vision probe, scene record -- and not the
# vector-only path, because a row in `image_vectors` with no scene record behind
# it is a hole every other screen in this service reads. These fake the whole
# ingest, so what they check is which path was asked for and what the ceiling
# reserved against it.


class FakeIngest:
    """`EmbeddingService`, narrowed to what the embed step calls.

    It reports the *measured* usage of a real ingest rather than nothing,
    because the ceiling is a running total: a fake that spent zero would let any
    ceiling admit every image and the budget test below would pass on a service
    that had no budget at all.
    """

    def __init__(self):
        self.calls = []
        self.history = []
        self.recorded = []

    async def ingest_image(self, image_bytes, mime_type, metadata=None, with_scene=None,
                           history=False):
        from app.core.budget import expected_image_usage
        from app.services.embedding_service import usage_report

        self.calls.append(with_scene)
        self.history.append(history)
        spent = usage_report(expected_image_usage(with_scene is not False), Settings())

        class Result:
            status = "success"
            usage = spent
            source_url = None
            # The corpus does not already hold these, so every one is a real
            # ingest. `test_dedup.py` covers the other answer.
            reused = False
            embedded = True

        return Result()

    async def record_url(self, link, result=None, message=None, size_bytes=0, mime_type="", metadata=None):
        self.recorded.append(link)


@pytest.fixture
def embed_step(monkeypatch):
    """`embed_missing` with the network and the model taken out of it.

    Patched on `app.core.area_embed`, where the step lives: the endpoint calls
    into it and so does the auto watcher, which is why it is not in either of
    them. `POST /area/search` still reaches exactly this code.
    """
    import app.core.area_embed as endpoint

    service = FakeIngest()

    async def fake_fetch(link):
        return b"bytes", "image/jpeg"

    monkeypatch.setattr(endpoint, "fetch_image", fake_fetch)
    monkeypatch.setattr(endpoint, "validate_image", lambda data: None)
    monkeypatch.setattr(endpoint, "get_embedding_service", lambda: service)
    monkeypatch.setattr(endpoint, "content_id", lambda data, prefix="sha": "sha-abc")
    return endpoint, service


async def test_the_embed_step_runs_a_full_ingest(embed_step):
    """`with_scene` true: the vision probe and the scene record are the point.
    The vector-only path would leave the corpus with a photograph it holds and
    cannot describe."""
    endpoint, service = embed_step
    from app.core.dealer_area import AreaReport

    report = AreaReport(dealer_id="D1", radius_m=500, top_k=5)
    report.missing_links = ["s3://a.jpg", "s3://b.jpg"]

    await endpoint.embed_missing(report, max_cost=0)

    assert service.calls == [True, True]
    assert report.embedded == 2
    assert report.embed_skipped == 0
    # Written whatever happened, so a link is not fetched twice by two searches.
    assert service.recorded == ["s3://a.jpg", "s3://b.jpg"]


async def test_a_neighbour_the_circle_buys_is_read_as_history(embed_step):
    """Not an upload: no door, and never on the upload funnel. On stage on
    2026-10-26 the circle asked the door about 42 neighbours, and the 10 it
    refused landed on Turned away."""
    endpoint, service = embed_step
    from app.core.dealer_area import AreaReport

    report = AreaReport(dealer_id="D1", radius_m=500, top_k=5)
    report.missing_links = ["s3://a.jpg", "s3://b.jpg"]

    await endpoint.embed_missing(report, max_cost=0)

    assert service.history == [True, True]


async def test_the_embed_step_follows_scene_analysis_enabled(embed_step, monkeypatch):
    """An install with no vision client is not asked for a vision call -- and is
    not quoted for one either, because the estimate reads the same flag."""
    endpoint, service = embed_step
    from app.core.dealer_area import AreaReport

    monkeypatch.setattr(endpoint, "get_settings", lambda: Settings(scene_analysis_enabled=False))
    report = AreaReport(dealer_id="D1", radius_m=500, top_k=5)
    report.missing_links = ["s3://a.jpg"]

    await endpoint.embed_missing(report, max_cost=0)
    assert service.calls == [False]


async def test_the_ceiling_stops_the_run_at_the_full_ingest_rate(embed_step):
    """The reservation is a full ingest's worst case now, vision retries
    included -- so a ceiling that bought thousands of vector-only images buys a
    handful of real ones, and the rest come back as skipped rather than
    silently unattempted."""
    endpoint, service = embed_step
    from app.core.dealer_area import AreaReport

    report = AreaReport(dealer_id="D1", radius_m=500, top_k=5)
    report.missing_links = [f"s3://{index}.jpg" for index in range(50)]

    await endpoint.embed_missing(report, max_cost=0.02)

    assert report.embedded < 50
    assert report.embed_skipped == 50 - report.embedded
    assert report.embedded + report.embed_failed + report.embed_skipped == 50


# --- and how many of them at once ------------------------------------------------
#
# `concurrency` is the one place in this service where a batch runs more than one
# image at a time. What these check is that it changes the wall clock and nothing
# else: the same links, the same ceiling, and the same prefix left behind when the
# ceiling stops the run.


class CountingIngest(FakeIngest):
    """`FakeIngest`, plus the high-water mark of how many ran at once.

    It yields inside the call, which is what makes the measurement mean
    anything: a fake that returned without awaiting would run to completion
    before the next lane started, and would report a peak of 1 however many
    lanes were asked for.
    """

    def __init__(self):
        super().__init__()
        self.in_flight = 0
        self.peak = 0

    async def ingest_image(self, image_bytes, mime_type, metadata=None, with_scene=None,
                           history=False):
        import asyncio

        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            # Twice, so a lane cannot slip past on a single scheduling turn.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            return await super().ingest_image(image_bytes, mime_type, metadata, with_scene,
                                              history)
        finally:
            self.in_flight -= 1


@pytest.fixture
def counting_step(monkeypatch):
    """`embed_step`, with a service that reports how many ran at once."""
    import app.core.area_embed as endpoint

    service = CountingIngest()

    async def fake_fetch(link):
        return b"bytes", "image/jpeg"

    monkeypatch.setattr(endpoint, "fetch_image", fake_fetch)
    monkeypatch.setattr(endpoint, "validate_image", lambda data: None)
    monkeypatch.setattr(endpoint, "get_embedding_service", lambda: service)
    monkeypatch.setattr(endpoint, "content_id", lambda data, prefix="sha": "sha-abc")
    return endpoint, service


def _report_with(links):
    from app.core.dealer_area import AreaReport

    report = AreaReport(dealer_id="D1", radius_m=500, top_k=5)
    report.missing_links = list(links)
    return report


def _worst_case() -> float:
    """One image's worst case, at the settings the run will actually use.

    The ceilings in the lane tests below are written as multiples of this rather
    than as dollars, and the difference is not cosmetic. A ceiling of $0.02 was
    "a bit less than two worst cases" when `SCENE_MAX_OUTPUT_TOKENS` was 2,000,
    and is "less than one" now that it is 5,000 -- so a fixed figure quietly
    turned a test about how lanes share a ceiling into a test that nothing is
    affordable at all, which passes for the wrong reason or fails for one.

    What those tests are about is the *relationship* between the ceiling and one
    image's reservation, so that is what they now state.
    """
    from app.config import get_settings
    from app.core.budget import Budget

    return Budget(0.0, get_settings(), with_scene=True).worst_case_image


async def test_the_default_is_still_one_image_at_a_time(counting_step):
    """Every other batch path in this service runs one at a time, and a caller
    that does not ask for lanes must get the same run it always did."""
    endpoint, service = counting_step
    report = _report_with(f"s3://{index}.jpg" for index in range(6))

    await endpoint.embed_missing(report, max_cost=0)

    assert service.peak == 1
    assert report.concurrency == 1
    assert report.embedded == 6


async def test_lanes_run_that_many_at_once_and_ingest_the_lot(counting_step):
    endpoint, service = counting_step
    report = _report_with(f"s3://{index}.jpg" for index in range(6))

    await endpoint.embed_missing(report, max_cost=0, concurrency=3)

    assert service.peak == 3
    assert report.concurrency == 3
    assert report.embedded == 6
    assert report.embed_skipped == 0
    assert sorted(service.recorded) == sorted(report.missing_links)


async def test_lanes_are_capped_by_the_length_of_the_list(counting_step):
    """Eight lanes over two links is two lanes, and the report says two -- a
    screen that echoed the number asked for would be reporting a run that never
    happened."""
    endpoint, service = counting_step
    report = _report_with(["s3://a.jpg", "s3://b.jpg"])

    await endpoint.embed_missing(report, max_cost=0, concurrency=8)

    assert report.concurrency == 2
    assert service.peak == 2


async def test_the_ceiling_holds_across_lanes(counting_step):
    """The reservation is what makes lanes safe. Eight of them share one
    ceiling, and each claims an image's worst case before it is dispatched, so
    the run cannot overrun on the strength of a total none of them has spent."""
    endpoint, service = counting_step
    report = _report_with(f"s3://{index}.jpg" for index in range(50))

    await endpoint.embed_missing(report, max_cost=0.02, concurrency=8)

    assert report.spent_usd <= 0.02
    assert report.embedded + report.embed_failed + report.embed_skipped == 50


async def test_a_tight_ceiling_admits_fewer_images_the_more_lanes_there_are(counting_step):
    """The cost of the guarantee above, and it is not a fault.

    A ceiling has to hold room for **every lane in flight** at its worst case,
    because none of them can be recalled once dispatched. So a ceiling of less
    than two worst cases admits several images run one at a time -- each
    finishes and gives back the difference between its worst case and what it
    actually cost -- and only one run eight at a time, because the second lane's
    reservation is refused before the first has given anything back. Nothing is
    overspent either way; the ceiling is simply the binding constraint on the
    lanes rather than the other way round, which is why the default ceiling is
    0.50 rather than a couple of cents.
    """
    endpoint, service = counting_step
    ceiling = _worst_case() * 1.7

    one_lane = _report_with(f"s3://{index}.jpg" for index in range(50))
    await endpoint.embed_missing(one_lane, max_cost=ceiling)

    many = _report_with(f"s3://{index}.jpg" for index in range(50))
    await endpoint.embed_missing(many, max_cost=ceiling, concurrency=8)

    assert many.embedded < one_lane.embedded
    assert one_lane.spent_usd <= ceiling
    assert many.spent_usd <= ceiling


async def test_a_ceiling_with_room_for_every_lane_admits_the_same_images(counting_step):
    """And with a ceiling that is not the binding constraint, the lane count
    changes the wall clock and nothing else."""
    endpoint, service = counting_step
    one_lane = _report_with(f"s3://{index}.jpg" for index in range(20))
    await endpoint.embed_missing(one_lane, max_cost=0.5)

    many = _report_with(f"s3://{index}.jpg" for index in range(20))
    await endpoint.embed_missing(many, max_cost=0.5, concurrency=4)

    assert many.embedded == one_lane.embedded == 20
    assert many.spent_usd == pytest.approx(one_lane.spent_usd)


async def test_a_run_the_ceiling_stopped_leaves_a_prefix(counting_step):
    """"Search the same circle again to carry on" is only true if what was
    attempted is the head of the list. Lanes claim from one cursor rather than
    taking a slice each, which is what keeps it a prefix rather than eight
    scattered fragments."""
    endpoint, service = counting_step
    report = _report_with(f"s3://{index}.jpg" for index in range(50))

    # Room for one image's reservation but not two, so the second lane is
    # refused and the run stops early -- which is the only state in which "was
    # what it attempted a prefix" is a question at all. A ceiling generous
    # enough to finish the list would pass this assertion by never being tested.
    await endpoint.embed_missing(report, max_cost=_worst_case() * 1.7, concurrency=4)

    attempted = report.embedded + report.embed_failed
    assert 0 < attempted < 50
    assert sorted(service.recorded) == sorted(report.missing_links[:attempted])


def test_the_route_takes_the_lane_count_and_reports_it(area_client, world, monkeypatch):
    """What ran, echoed back onto the answer, so a screen can say it."""
    import app.core.area_embed as endpoint

    service = CountingIngest()

    async def fake_fetch(link):
        return b"bytes", "image/jpeg"

    monkeypatch.setattr(endpoint, "fetch_image", fake_fetch)
    monkeypatch.setattr(endpoint, "validate_image", lambda data: None)
    monkeypatch.setattr(endpoint, "get_embedding_service", lambda: service)
    monkeypatch.setattr(endpoint, "content_id", lambda data, prefix="sha": "sha-abc")

    visits, urls, vectors = world
    for index in range(4):
        lat, lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=50 + index)
        visits.everything.append(visit(f"s3://fresh{index}.jpg", lat, lon, dealer="D7"))

    body = area_client.post(
        "/api/v1/area/search",
        data={
            "dealer_id": "D1",
            "radius_m": 500,
            "top_k": 5,
            "embed_missing": "true",
            "max_cost": "0",
            "concurrency": "3",
        },
    ).json()
    assert body["concurrency"] == 3
    assert body["embedded"] == 4
    assert service.peak == 3


def test_a_lane_count_past_the_ceiling_is_refused(area_client):
    """Eight is the ceiling, because the far end is one rate-limited account."""
    response = area_client.post(
        "/api/v1/area/search",
        data={"dealer_id": "D1", "radius_m": 500, "concurrency": "20"},
    )
    assert response.status_code == 422


def test_the_route_returns_a_plan_before_it_spends(area_client, world):
    visits, urls, vectors = world
    stray_lat, stray_lon = _shift(CENTRE_LAT, CENTRE_LON, east_m=100)
    visits.everything.append(visit("s3://stray.jpg", stray_lat, stray_lon, dealer="D6"))
    body = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "top_k": 5}
    ).json()
    assert body["planned"] is True
    assert body["need_embed"] >= 1
    assert body["estimated_cost_usd"] > 0
    assert body["spent_usd"] == 0.0
    assert body["embedded"] == 0
    assert "Nothing has been spent yet" in body["message"]
    # A plan is still a usable partial answer, not an empty one.
    assert len(body["matches"]) > 0


def test_a_full_circle_is_not_reported_as_a_plan(area_client):
    """Nothing is missing, so there is nothing to approve and no quotation."""
    body = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 200, "top_k": 5}
    ).json()
    assert body["planned"] is False
    assert body["need_embed"] == 0
    assert body["spent_usd"] == 0.0


def test_top_k_reaches_a_thousand(area_client):
    """A circle can hold thousands of rows and a reviewer exporting one wants
    all of them. `top_k` only decides how many come back -- the ranking already
    ran over every candidate -- so the ceiling is about response size."""
    response = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "top_k": 1000}
    )
    assert response.status_code == 200


def test_top_k_past_the_ceiling_is_refused(area_client):
    """Past a thousand the answer is a dataset rather than a screenful, and one
    row carries a link, a visit and 55 scene fields."""
    response = area_client.post(
        "/api/v1/area/search", data={"dealer_id": "D1", "radius_m": 500, "top_k": 1001}
    )
    assert response.status_code == 422


# --- choosing the reference --------------------------------------------------------
#
# The area is scored against ONE of the dealer's own photographs. This is the
# list that choice is made from, and what it must not do is embed, download or
# rank anything -- it is a lookup, not a search.


def references(world, **kwargs):
    visits, urls, vectors = world
    return list_references(
        kwargs.pop("dealer_id", "D1"),
        visit_db=visits,
        url_store=urls,
        vector_store=vectors,
        settings=Settings(),
        **kwargs,
    )


def test_the_reference_list_is_this_dealers_own_visits(world):
    report = references(world)
    assert [option.visit.source_url for option in report.options] == [
        "s3://ref.jpg",
        "s3://second.jpg",
        "s3://third.jpg",
    ]
    assert report.dealer_visits == 3


def test_the_reference_list_says_which_are_in_the_corpus(world):
    """`indexed` is what makes the choice free. It means a vector is actually
    stored -- not merely that `image_urls` has a row, which is the state the
    search cannot use without ingesting again."""
    visits, urls, vectors = world
    vectors.vectors.pop("img-third")  # logged in image_urls, absent from the mirror
    report = references(world)
    found = {option.visit.source_url: option.indexed for option in report.options}
    assert found["s3://ref.jpg"] is True
    assert found["s3://third.jpg"] is False
    assert report.indexed == 2


def test_the_reference_list_marks_the_one_the_search_would_pick(world):
    """The same choice `plan_area` makes with no `reference_url`: the newest of
    this dealer's photographs that the corpus already holds."""
    report = references(world)
    default = [option.visit.source_url for option in report.options if option.is_default]
    assert default == ["s3://ref.jpg"]

    plan = plan_area(
        "D1", 500, 5, visit_db=world[0], url_store=world[1], vector_store=world[2],
        settings=Settings(),
    )
    assert plan.reference_url == default[0]


def test_the_default_skips_a_photograph_with_no_stored_vector(world):
    visits, urls, vectors = world
    vectors.vectors.pop("img-ref")
    report = references(world)
    default = [option.visit.source_url for option in report.options if option.is_default]
    assert default == ["s3://second.jpg"]


def test_nothing_is_marked_default_when_the_corpus_holds_none_of_them(world):
    visits, urls, vectors = world
    for link in ("s3://ref.jpg", "s3://second.jpg", "s3://third.jpg"):
        urls.mapping.pop(link)
    report = references(world)
    assert not any(option.is_default for option in report.options)
    assert report.indexed == 0
    assert "holds none of them" in report.message


def test_the_same_link_on_two_visits_is_offered_once(world):
    """A choice between two identical things is not a choice."""
    visits, urls, vectors = world
    visits.by_dealer["D1"].append(visit("s3://ref.jpg", CENTRE_LAT, CENTRE_LON))
    report = references(world)
    links = [option.visit.source_url for option in report.options]
    assert links.count("s3://ref.jpg") == 1
    assert report.dealer_visits == 3


def test_the_reference_list_truncates_and_says_so(world):
    report = references(world, limit=2)
    assert len(report.options) == 2
    assert report.truncated is True
    assert "there are more" in report.message


def test_the_reference_list_embeds_and_downloads_nothing(world):
    """A lookup, not a search: no vector is asked for that `image_urls` did not
    name, and no photograph is fetched at all."""
    visits, urls, vectors = world
    references(world)
    asked = {doc_id for call in vectors.asked for doc_id in call}
    assert asked <= set(urls.mapping.values())
    assert visits.box_calls == []


def test_an_unknown_dealer_has_no_references(world):
    with pytest.raises(AreaSearchError, match="No visit in"):
        references(world, dealer_id="nobody")


def test_a_blank_dealer_is_refused(world):
    with pytest.raises(AreaSearchError, match="Supply a dealer number"):
        references(world, dealer_id="   ")


@pytest.fixture
def reference_client(world, monkeypatch):
    """The references route, over the fakes."""
    import app.api.v1.endpoints.area as endpoint

    visits, urls, vectors = world

    def patched(dealer_id, limit=100, **kwargs):
        return list_references(
            dealer_id, limit, visit_db=visits, url_store=urls, vector_store=vectors,
            settings=Settings(),
        )

    monkeypatch.setattr(endpoint, "list_references", patched)
    with TestClient(create_app()) as client:
        yield client


def test_the_references_route_answers(reference_client):
    response = reference_client.get("/api/v1/area/references", params={"dealer_id": "D1"})
    assert response.status_code == 200
    body = response.json()
    assert body["dealer_id"] == "D1"
    assert body["indexed"] == 3
    assert body["options"][0]["source_url"] == "s3://ref.jpg"
    assert body["options"][0]["is_default"] is True
    assert body["options"][0]["visit"]["dealer_id"] == "D1"
    assert body["message"]


def test_the_references_route_refuses_an_unknown_dealer(reference_client):
    response = reference_client.get("/api/v1/area/references", params={"dealer_id": "nobody"})
    assert response.status_code == 400
    assert "No visit in" in response.json()["detail"]


def test_a_reference_chosen_from_the_list_is_what_the_search_uses(area_client, reference_client):
    """The two routes end to end: what the list offers is what the search
    accepts, which is the whole point of the list existing."""
    listed = reference_client.get(
        "/api/v1/area/references", params={"dealer_id": "D1"}
    ).json()["options"]
    chosen = listed[-1]["source_url"]

    body = area_client.post(
        "/api/v1/area/search",
        data={"dealer_id": "D1", "radius_m": 500, "top_k": 5, "reference_url": chosen},
    ).json()
    assert body["reference_url"] == chosen


# --- the two dropdowns --------------------------------------------------------
#
# A reviewer works from a category -- "the Active SSIL dealers" -- and the screen
# only took a dealer number, which is the answer to a question they had no way to
# ask. `dealer_master` is where the type lives; these two routes are the pair the
# screen walks down.


class FakeMaster:
    """`account_type_tbl` and `dealer_master`, as the two dropdowns read them."""

    def __init__(self, types, dealers):
        self.types = types
        self.dealers = dealers
        self.calls = []

    def dealer_types(self):
        return [
            DealerType(account_type_id=i, account_title=title, short_name=short, dealers=n)
            for i, title, short, n in self.types
        ]

    def dealers_of_type(self, account_type_id, query=None, limit=200):
        self.calls.append((account_type_id, query, limit))
        found = [
            DealerOption(dealer_id=number, dealer_name=name)
            for type_id, number, name in self.dealers
            if type_id == account_type_id
            and (not query or query in number or query.lower() in (name or "").lower())
        ]
        return found[:limit]


@pytest.fixture
def master_client(monkeypatch):
    import app.api.v1.endpoints.area as endpoint

    master = FakeMaster(
        types=[(10, "IHB OWNER", "IHB", 350561), (4, "Mason/Contractor", "MSN", 84884)],
        dealers=[
            (4, "52830", "M/S DHOODHNATH GUPTA"),
            (4, "40219", "RAJIV KUMAR AGRAWAL"),
            (10, "233174761", "RAJKUMAR"),
        ],
    )
    monkeypatch.setattr(endpoint, "get_visit_db", lambda: master)
    with TestClient(create_app()) as client:
        client.master = master
        yield client


def test_the_dealer_types_route_answers_commonest_first(master_client):
    response = master_client.get("/api/v1/area/dealer-types")
    assert response.status_code == 200
    body = response.json()
    assert [t["account_title"] for t in body["types"]] == ["IHB OWNER", "Mason/Contractor"]
    assert body["types"][0]["account_type_id"] == 10
    assert body["types"][0]["dealers"] == 350561
    assert body["message"]


def test_the_dealers_route_lists_one_types_numbers(master_client):
    response = master_client.get("/api/v1/area/dealers", params={"account_type_id": 4})
    assert response.status_code == 200
    body = response.json()
    assert body["account_type_id"] == 4
    assert [d["dealer_id"] for d in body["dealers"]] == ["52830", "40219"]
    assert body["truncated"] is False


def test_the_dealers_route_narrows_by_the_search(master_client):
    response = master_client.get(
        "/api/v1/area/dealers", params={"account_type_id": 4, "q": "402"}
    )
    assert [d["dealer_id"] for d in response.json()["dealers"]] == ["40219"]
    assert master_client.master.calls[-1] == (4, "402", 200)


def test_the_dealers_route_says_when_the_limit_cut_the_list(master_client):
    response = master_client.get(
        "/api/v1/area/dealers", params={"account_type_id": 4, "limit": 1}
    )
    body = response.json()
    assert len(body["dealers"]) == 1
    assert body["truncated"] is True
    assert "there are more" in body["message"]


def test_a_type_with_nothing_to_search_says_so_rather_than_returning_a_bare_list(master_client):
    """The list is only dealers with a photograph. Empty is a real answer and
    the message has to say why, or the screen reads as broken."""
    response = master_client.get("/api/v1/area/dealers", params={"account_type_id": 6})
    assert response.status_code == 200
    body = response.json()
    assert body["dealers"] == []
    assert "photographed visit" in body["message"]


def test_a_type_that_is_not_an_id_is_refused_by_the_route(master_client):
    response = master_client.get(
        "/api/v1/area/dealers", params={"account_type_id": "Mason/Contractor"}
    )
    assert response.status_code == 422
