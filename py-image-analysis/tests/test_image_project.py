"""Mapping a photograph to the CRM site it is of.

Two things are worth pinning here, and both are mistakes this module already
made once:

  * **the key is the LINK, not the content hash.** `image_id` is a hash of the
    bytes, so one photograph filed against several visits shares it -- which is
    the fraud case -- and keying on it kept only the last mapping. Measured on
    the corpus: 3,984 links, 3,973 distinct ids, one photograph under seven
    links;
  * **the basis travels with the id.** An account is not a site: one dealer has
    276 projects, so a `recent` pick is a guess and must not be presented as
    this photograph's site.

The dealer resolution is faked rather than read: what matters is that the dealer
comes from the CRM row for the photograph's OWN link, and a fake is the only way
to assert that it is not taken from anywhere else.
"""
import pytest

from app.core.image_project import (
    BASES,
    TOO_MANY_TO_GUESS,
    ImageProject,
    resolve_for_urls,
)
from app.core.url_record import url_key


class FakeVisit:
    """Enough of `VisitDetail` for the resolver."""

    def __init__(self, dealer_id, latitude=None, longitude=None, dh_id=None):
        self.dealer_id = dealer_id
        self.latitude = latitude
        self.longitude = longitude
        self.dh_id = dh_id


class FakeVisitDb:
    """`details_for_urls` and `floor_estimate_candidates`, and nothing else."""

    def __init__(self, visits, projects):
        self.visits = visits
        self.projects = projects
        self.asked_urls = []
        self.asked_dealers = []

    def details_for_urls(self, urls):
        self.asked_urls.append(list(urls))
        return {url: self.visits[url] for url in urls if url in self.visits}

    def floor_estimate_candidates(self, dealer_ids, limit_per_dealer=40):
        self.asked_dealers.append(sorted(dealer_ids))
        return {one: self.projects.get(one, []) for one in dealer_ids}


def project(project_id, latitude=None, longitude=None, floors=4, dealer="D1"):
    """One `rec_project_account_tbl` row as `floor_estimate_candidates` returns it."""
    return {
        "dealer_id": dealer,
        "project_id": project_id,
        "project_date": "2026-01-01",
        "latitude": latitude,
        "longitude": longitude,
        "floors_estimated": floors,
        "total_floor_raw": 4,
        "noof_floor": floors,
    }


# --- the standing of a mapping ------------------------------------------------


@pytest.mark.parametrize("basis", ["fix", "only"])
def test_matched_on_the_ground_or_the_only_project_may_be_shown(basis):
    assert ImageProject(image_id="i", project_id=7, basis=basis, project_count=1).trustworthy


def test_a_guess_out_of_many_projects_may_not_be_shown_as_the_site():
    """`recent` means nothing matched on the ground. Out of 276 it is noise, and
    a screen drawing it as the site would be asserting something nothing
    supports."""
    many = ImageProject(image_id="i", project_id=7, basis="recent", project_count=276)
    assert not many.trustworthy

    few = ImageProject(
        image_id="i", project_id=7, basis="recent", project_count=TOO_MANY_TO_GUESS
    )
    assert few.trustworthy


def test_no_project_is_never_trustworthy():
    """`none` is the ordinary case for a dealer with no IHB site, and it is not a
    mapping -- so nothing may be drawn from it."""
    assert not ImageProject(image_id="i", project_id=None, basis="none").trustworthy


def test_every_basis_the_resolver_can_report_is_named():
    """`BASES` is what a screen ranks and filters on. A basis the resolver could
    produce and this tuple did not name would sort last silently."""
    assert set(BASES) == {"fix", "only", "recent", "none"}


# --- the mapping itself -------------------------------------------------------


def test_the_project_nearest_the_photographs_own_fix_wins():
    url = "https://s3/one.jpg"
    db = FakeVisitDb(
        visits={url: FakeVisit("D1", 26.0, 85.0, dh_id=11)},
        projects={"D1": [
            project(100, 26.09, 85.0),   # about 10 km away
            project(200, 26.0002, 85.0),  # about 22 m away
        ]},
    )

    out = resolve_for_urls([("img-a", url)], visit_db=db, radius_m=150.0)

    assert len(out) == 1
    assert out[0].project_id == 200
    assert out[0].basis == "fix"
    assert out[0].distance_m is not None and out[0].distance_m < 60
    assert out[0].dealer_id == "D1"
    assert out[0].dh_id == 11
    assert out[0].trustworthy


def test_the_dealer_comes_from_the_crm_row_for_this_link():
    """**Not from our own `dealer_id` columns.** 558 of 1,008 `image_intake` rows
    name the dealer the RUN was about -- an area-search anchor -- rather than the
    photograph's, so mapping through those would attribute one dealer's sites to
    another's photographs."""
    url = "https://s3/two.jpg"
    db = FakeVisitDb(
        visits={url: FakeVisit("THE-REAL-DEALER", 26.0, 85.0)},
        projects={"THE-REAL-DEALER": [project(300, 26.0, 85.0, dealer="THE-REAL-DEALER")]},
    )

    out = resolve_for_urls([("img-b", url)], visit_db=db)

    assert out[0].dealer_id == "THE-REAL-DEALER"
    assert out[0].project_id == 300
    # The dealer asked about is the one on the visit, and only that one.
    assert db.asked_dealers == [["THE-REAL-DEALER"]]


def test_a_link_the_crm_has_no_visit_for_is_recorded_as_none_with_a_reason():
    """Recorded rather than skipped: the photograph exists and has no site, and
    saying so is what stops the next run asking again for nothing."""
    out = resolve_for_urls(
        [("img-c", "https://s3/unknown.jpg")],
        visit_db=FakeVisitDb(visits={}, projects={}),
    )

    assert out[0].basis == "none"
    assert out[0].project_id is None
    assert "no visit for this link" in out[0].note
    assert out[0].url_sha256 == url_key("https://s3/unknown.jpg")


def test_an_account_with_no_project_is_not_an_error():
    """Ordinary: 27 of 60 sampled accounts are dealers and masons with no IHB
    site at all."""
    url = "https://s3/three.jpg"
    db = FakeVisitDb(visits={url: FakeVisit("D9", 26.0, 85.0)}, projects={"D9": []})

    out = resolve_for_urls([("img-d", url)], visit_db=db)

    assert out[0].basis == "none"
    assert out[0].dealer_id == "D9"
    assert not out[0].trustworthy


def test_one_photograph_under_two_links_maps_twice():
    """The reason the key is the link.

    The same bytes filed against two visits share an `image_id`. Keying on that
    collapsed them and kept the last write, which threw away the one comparison
    a reviewer wants: the same photograph against two different sites.
    """
    first, second = "https://s3/same-a.jpg", "https://s3/same-b.jpg"
    db = FakeVisitDb(
        visits={
            first: FakeVisit("D1", 26.0, 85.0),
            second: FakeVisit("D2", 27.0, 86.0),
        },
        projects={
            "D1": [project(400, 26.0, 85.0, dealer="D1")],
            "D2": [project(500, 27.0, 86.0, dealer="D2")],
        },
    )

    out = resolve_for_urls([("img-same", first), ("img-same", second)], visit_db=db)

    assert len(out) == 2
    assert {one.project_id for one in out} == {400, 500}
    # One content hash, two keys -- so both rows survive a write.
    assert len({one.image_id for one in out}) == 1
    assert len({one.url_sha256 for one in out}) == 2


def test_a_link_with_no_image_id_is_still_mapped():
    """1,029 links were refused at the gate, so they hold no image in the corpus
    -- and they hold a visit, a dealer and a site the Turned away screen wants
    named."""
    url = "https://s3/refused.jpg"
    db = FakeVisitDb(
        visits={url: FakeVisit("D1", 26.0, 85.0)},
        projects={"D1": [project(600, 26.0, 85.0)]},
    )

    out = resolve_for_urls([("", url)], visit_db=db)

    assert len(out) == 1
    assert out[0].image_id == ""
    assert out[0].project_id == 600
    assert out[0].url_sha256 == url_key(url)


def test_a_pair_with_no_link_cannot_be_mapped_and_is_dropped():
    """The link is the key, so a row without one has nowhere to go."""
    assert resolve_for_urls([("img-e", "")], visit_db=FakeVisitDb({}, {})) == []


def test_the_visit_lookup_is_one_call_for_the_whole_batch():
    """The link column carries no index, so this is the expensive read: one scan
    per batch, never one per photograph."""
    urls = [f"https://s3/{n}.jpg" for n in range(5)]
    db = FakeVisitDb(
        visits={url: FakeVisit("D1", 26.0, 85.0) for url in urls},
        projects={"D1": [project(700, 26.0, 85.0)]},
    )

    resolve_for_urls([(f"img-{n}", url) for n, url in enumerate(urls)], visit_db=db)

    assert len(db.asked_urls) == 1
    assert len(db.asked_urls[0]) == 5
