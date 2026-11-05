"""What one upload gets compared against, and what it must never cost.

Four ways of looking, each blind to what the others find. The assertions that
matter are about money and about not losing a finding:

  * `nearest_match` is the WHOLE corpus and not the circle -- a photograph reused
    forty kilometres away is the case the geofence and the three fixed bars
    between them cannot see, and it is the case this service exists for;
  * a candidate the corpus has never read is dropped and counted, **never
    ingested** -- filling a bucket would cost $0.002828 a head, more than the
    verdict it feeds;
  * the buckets overlap on purpose and the labels are kept by union, because a
    photograph three ways found independently is stronger evidence than one;
  * the upload is not a candidate for itself, by link or by id;
  * nothing here calls Gemini at all.
"""
import pytest

from app.config import Settings
from app.core.candidates import BUCKETS, IDENTITY_BUCKET, SAME_USER_BUCKET, gather
from app.core.dealer_area import AreaCandidate, AreaReport
from app.core.visit_db import VisitDetail

HERE = (22.5726, 88.3639)


def settings(**overrides):
    base = {
        "candidate_same_dealer": 10,
        "candidate_nearest_date": 10,
        "candidate_nearest_place": 10,
        "candidate_nearest_match": 5,
        "candidate_max": 25,
        # Off unless a test turns it on with a fake print store: left on, it
        # would reach for the record database's `image_prints`. See
        # tests/test_near_copy.py for the check itself.
        "near_copy_enabled": False,
    }
    base.update(overrides)
    return Settings(**base)


def visit(url, date="2025-07-01", dealer="D1", user="U1", lat=22.5726, lon=88.3639):
    return VisitDetail(
        source_url=url,
        visit_date=date,
        latitude=lat,
        longitude=lon,
        dealer_id=dealer,
        post_user=user,
    )


class FakeVisits:
    """`dealerhistory`, answering from a list. One indexed lookup, in reality."""

    def __init__(self, rows=(), details=None):
        self.rows = list(rows)
        self.details = dict(details or {})
        self.calls = []

    def site_visits(self, dealer_id, limit=0, **kwargs):
        self.calls.append(("site_visits", dealer_id, limit))
        return list(self.rows)

    def details_for_urls(self, urls):
        self.calls.append(("details_for_urls", tuple(urls)))
        return {url: self.details[url] for url in urls if url in self.details}


class FakeUrls:
    def __init__(self, mapping):
        self.mapping = dict(mapping)
        self.asked = []

    def image_ids_for_urls(self, urls):
        self.asked.append(list(urls))
        return {url: self.mapping[url] for url in urls if url in self.mapping}

    def for_image(self, image_id):
        """The join read the other way, oldest first -- insertion order here."""
        return [{"source_url": url} for url, held in self.mapping.items() if held == image_id]


class FakeVectors:
    def __init__(self, vectors=None, hits=()):
        self.vectors = dict(vectors or {})
        self.hits = list(hits)
        self.searches = 0

    def get_vector(self, doc_id):
        return self.vectors.get(doc_id)

    def get_vectors(self, doc_ids):
        return {i: self.vectors[i] for i in doc_ids if i in self.vectors}

    def search(self, vector, top_k=5, filter_metadata=None):
        self.searches += 1
        return self.hits[:top_k]


class FakeScenes:
    def __init__(self, rows=None):
        self.rows = dict(rows or {})
        self.calls = 0

    def get_many(self, image_ids):
        self.calls += 1
        return {i: self.rows[i] for i in image_ids if i in self.rows}


def run(**overrides):
    kwargs = dict(
        upload_url="s3://upload.jpg",
        upload_image_id="img_upload",
        dealer_id="D1",
        latitude=HERE[0],
        longitude=HERE[1],
        visit_date="2025-08-01",
        post_user="U1",
        settings=settings(),
        visit_db=FakeVisits(),
        url_store=FakeUrls({}),
        vector_store=FakeVectors(),
        scene_store=FakeScenes(),
        report=None,
    )
    kwargs.update(overrides)
    upload_url = kwargs.pop("upload_url")
    upload_id = kwargs.pop("upload_image_id")
    return gather(upload_url, upload_id, **kwargs)


# --- the four buckets ------------------------------------------------------------


def test_the_account_is_asked_once_for_two_buckets():
    """The recency ordering and the date-distance ordering are two sorts of the
    same rows, so they are one query between them."""
    visits = FakeVisits([visit("s3://a.jpg"), visit("s3://b.jpg")])
    found = run(
        visit_db=visits,
        url_store=FakeUrls({"s3://a.jpg": "img_a", "s3://b.jpg": "img_b"}),
    )

    assert [call for call in visits.calls if call[0] == "site_visits"] == [
        ("site_visits", "D1", 60)
    ]
    assert {one.image_id for one in found.candidates} == {"img_a", "img_b"}


def test_the_date_bucket_takes_the_closest_either_side():
    visits = FakeVisits([
        visit("s3://far.jpg", date="2024-01-01"),
        visit("s3://near.jpg", date="2025-07-30"),
        visit("s3://also.jpg", date="2025-08-04"),
    ])
    found = run(
        visit_db=visits,
        settings=settings(candidate_same_dealer=0, candidate_nearest_date=2),
        url_store=FakeUrls({
            "s3://far.jpg": "img_far", "s3://near.jpg": "img_near",
            "s3://also.jpg": "img_also",
        }),
    )

    picked = {one.image_id for one in found.candidates}
    assert picked == {"img_near", "img_also"}


def test_the_place_bucket_is_free_and_comes_from_the_ranking_already_computed():
    """`plan_area` ran a moment earlier and ranked the circle. Re-querying it
    here would be a second copy of a four-second unindexed scan."""
    report = AreaReport(dealer_id="D1", radius_m=300.0, top_k=10)
    report.matches = [
        AreaCandidate(visit=visit("s3://upload.jpg"), distance_m=0.0,
                      image_id="img_upload", score=1.0, is_reference=True),
        AreaCandidate(visit=visit("s3://near.jpg"), distance_m=40.0,
                      image_id="img_near", score=0.9),
        AreaCandidate(visit=visit("s3://unread.jpg"), distance_m=10.0,
                      image_id=None, score=None),
    ]
    visits = FakeVisits()
    found = run(report=report, visit_db=visits)

    assert [one.image_id for one in found.candidates] == ["img_near"]
    assert "nearest_place" in found.candidates[0].buckets
    # The reference is the upload itself, and the unindexed row has nothing to
    # compare -- neither is a candidate.
    assert not any(call[0] == "site_visits" for call in visits.calls if call[1] is None)


def test_the_match_bucket_is_the_whole_corpus_and_not_the_circle():
    """The finding this service exists for. No geofence can see a photograph
    reused forty kilometres away."""
    vectors = FakeVectors(
        vectors={"img_upload": [1.0, 0.0], "img_far": [0.99, 0.01]},
        hits=[
            ("img_upload", 1.0, {"source_url": "s3://upload.jpg"}),
            ("img_far", 0.97, {"source_url": "s3://faraway.jpg"}),
        ],
    )
    found = run(vector_store=vectors)

    assert vectors.searches == 1
    assert [one.image_id for one in found.candidates] == ["img_far"]
    assert found.candidates[0].buckets == ["nearest_match"]
    # The score the search already computed is kept, not recomputed.
    assert found.candidates[0].similarity == 0.97


def test_the_match_bucket_skips_the_upload_finding_itself():
    vectors = FakeVectors(
        vectors={"img_upload": [1.0, 0.0]},
        hits=[("img_upload", 1.0, {"source_url": "s3://upload.jpg"})],
    )
    found = run(vector_store=vectors)

    assert found.candidates == []


# --- the union -------------------------------------------------------------------


def test_a_photograph_several_buckets_found_keeps_every_label():
    """One photograph with three reasons to be here, not three candidates. The
    reasons are evidence and the model is told all of them."""
    report = AreaReport(dealer_id="D1", radius_m=300.0, top_k=10)
    report.matches = [
        AreaCandidate(visit=visit("s3://a.jpg"), distance_m=40.0,
                      image_id="img_a", score=0.93)
    ]
    found = run(
        report=report,
        visit_db=FakeVisits([visit("s3://a.jpg", date="2025-08-02")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a"}),
        vector_store=FakeVectors(
            vectors={"img_upload": [1.0, 0.0], "img_a": [0.9, 0.1]},
            hits=[("img_a", 0.93, {"source_url": "s3://a.jpg"})],
        ),
    )

    assert len(found.candidates) == 1
    assert set(found.candidates[0].buckets) == set(BUCKETS)


def test_two_links_onto_one_photograph_are_one_candidate():
    """Sending both would put the same questionnaire in front of the model twice
    at full price."""
    found = run(
        visit_db=FakeVisits([visit("s3://one.jpg"), visit("s3://two.jpg")]),
        url_store=FakeUrls({"s3://one.jpg": "img_x", "s3://two.jpg": "img_x"}),
    )

    assert len(found.candidates) == 1


# --- what is never done ----------------------------------------------------------


def test_a_candidate_the_corpus_has_not_read_is_dropped_and_counted():
    """Filling a bucket by ingesting would cost $0.002828 a head -- more than the
    verdict it feeds. A thin list is reported as thin rather than read as
    "nothing nearby", which would be a much stronger claim than the truth."""
    found = run(
        visit_db=FakeVisits([visit("s3://known.jpg"), visit("s3://unread.jpg")]),
        url_store=FakeUrls({"s3://known.jpg": "img_known"}),
    )

    assert [one.image_id for one in found.candidates] == ["img_known"]
    assert found.dropped_unread == 1
    assert any("never been read into the corpus" in gap for gap in found.gaps)


def test_the_upload_is_never_a_candidate_for_itself():
    """It would come back at 1.0 and read as the strongest finding on the row."""
    found = run(
        visit_db=FakeVisits([visit("s3://upload.jpg"), visit("s3://other.jpg")]),
        url_store=FakeUrls({
            "s3://upload.jpg": "img_upload", "s3://other.jpg": "img_other",
        }),
    )

    assert [one.image_id for one in found.candidates] == ["img_other"]


# --- reading back what was already bought ------------------------------------------


def test_the_cosines_come_from_one_batch_read_of_stored_vectors():
    """Nothing is embedded. Every vector involved was paid for at ingestion."""
    vectors = FakeVectors(vectors={
        "img_upload": [1.0, 0.0],
        "img_a": [1.0, 0.0],
        "img_b": [0.0, 1.0],
    })
    found = run(
        visit_db=FakeVisits([visit("s3://a.jpg"), visit("s3://b.jpg")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a", "s3://b.jpg": "img_b"}),
        vector_store=vectors,
    )

    scored = {one.image_id: one.similarity for one in found.candidates}
    assert scored["img_a"] == pytest.approx(1.0)
    assert scored["img_b"] == pytest.approx(0.0)


def test_every_questionnaire_is_read_in_one_query():
    scenes = FakeScenes({
        "img_upload": {"image_usable": True, "primary_subject": "shop_exterior"},
        "img_a": {"image_usable": True, "primary_subject": "building_under_construction"},
    })
    found = run(
        visit_db=FakeVisits([visit("s3://a.jpg")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a"}),
        scene_store=scenes,
    )

    assert scenes.calls == 1
    assert found.upload.fields["primary_subject"] == "shop_exterior"
    assert found.candidates[0].fields["primary_subject"] == "building_under_construction"


def test_a_field_the_row_predates_is_absent_rather_than_null():
    """A row written before a field existed must read as silent on it, never as
    answered null -- the difference is what the whole schema exists to keep."""
    found = run(
        visit_db=FakeVisits([visit("s3://a.jpg")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a"}),
        scene_store=FakeScenes({"img_a": {"image_usable": True}}),
    )

    assert "rephotograph_suspected" not in found.candidates[0].fields


def test_a_candidate_with_no_questionnaire_is_named_as_a_gap():
    found = run(
        visit_db=FakeVisits([visit("s3://a.jpg")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a"}),
        scene_store=FakeScenes({}),
    )

    assert any("vector but no questionnaire" in gap for gap in found.gaps)


# --- identity ---------------------------------------------------------------------


def test_a_byte_identical_candidate_is_marked():
    """`image_id` is a hash of the bytes. This is the single most useful thing in
    the whole list, and `judge_upload` answers it without opening a call."""
    found = run(
        visit_db=FakeVisits([visit("s3://elsewhere.jpg", dealer="D2")]),
        url_store=FakeUrls({"s3://elsewhere.jpg": "img_upload"}),
    )

    assert found.candidates[0].same_image is True
    assert found.duplicates == found.candidates


def test_the_same_file_under_another_link_is_found_when_no_bucket_picks_it():
    """The account does not hold it, the circle does not hold it, and the match
    bucket skips it because an identical file IS the upload's own vector. The URL
    log is asked outright, or the one free finding is left to luck."""
    found = run(
        visit_db=FakeVisits(details={"s3://elsewhere.jpg": visit("s3://elsewhere.jpg", dealer="D2")}),
        url_store=FakeUrls({"s3://upload.jpg": "img_upload", "s3://elsewhere.jpg": "img_upload"}),
        vector_store=FakeVectors(
            vectors={"img_upload": [1.0, 0.0]},
            hits=[("img_upload", 1.0, {"source_url": "s3://upload.jpg"})],
        ),
    )

    assert [one.source_url for one in found.candidates] == ["s3://elsewhere.jpg"]
    assert found.candidates[0].same_image is True
    assert found.candidates[0].buckets == [IDENTITY_BUCKET]
    assert found.candidates[0].same_dealer is False
    assert found.candidates[0].similarity == pytest.approx(1.0)


def test_the_uploads_own_link_is_not_another_filing_of_it():
    found = run(url_store=FakeUrls({"s3://upload.jpg": "img_upload"}))

    assert found.candidates == []


def test_every_other_filing_of_the_same_file_is_kept():
    """Which account each was filed against is not known until the visit rows are
    attached, so folding them into the first would hide a filing on another
    account behind one on the same account."""
    found = run(
        visit_db=FakeVisits(details={
            "s3://same-account.jpg": visit("s3://same-account.jpg", dealer="D1"),
            "s3://other-account.jpg": visit("s3://other-account.jpg", dealer="D2"),
        }),
        url_store=FakeUrls({
            "s3://same-account.jpg": "img_upload",
            "s3://other-account.jpg": "img_upload",
        }),
    )

    assert [one.same_dealer for one in found.candidates] == [True, False]
    assert all(one.same_image for one in found.candidates)
    assert [one.index for one in found.candidates] == [1, 2]


def test_the_same_file_is_never_what_candidate_max_cuts():
    """The cap cuts from the end, and the candidate that settles the verdict
    without a call must not be at the end."""
    rows = [visit(f"s3://n{i}.jpg") for i in range(10)]
    links = {f"s3://n{i}.jpg": f"img_{i}" for i in range(10)}
    links["s3://elsewhere.jpg"] = "img_upload"
    found = run(
        visit_db=FakeVisits(rows),
        settings=settings(candidate_max=3),
        url_store=FakeUrls(links),
    )

    assert len(found.candidates) == 3
    assert found.candidates[0].same_image is True


def test_a_file_on_record_many_times_is_bounded_and_says_so():
    found = run(
        url_store=FakeUrls({f"s3://copy{i}.jpg": "img_upload" for i in range(9)}),
    )

    assert len(found.candidates) == 5
    assert any("under 9 other links" in gap for gap in found.gaps)


def test_a_url_log_that_cannot_say_who_else_filed_it_is_a_named_gap():
    class Unreadable(FakeUrls):
        def for_image(self, image_id):
            raise RuntimeError("image_urls is unreachable")

    found = run(url_store=Unreadable({}))

    assert found.candidates == []
    assert any("other filings of this same file" in gap for gap in found.gaps)


def test_a_decoy_filed_twice_is_found_as_the_same_file(monkeypatch):
    """A photograph filed into the decoy table is in neither the account's visits
    nor the circle -- both are read out of `dealerhistory` -- so the second
    filing of one file went through five times without being called that."""
    import app.core.decoy_db as decoy_db

    class Decoys:
        def get(self, dh_id):
            return {
                "dh_id": dh_id, "source_url": f"decoy://{dh_id}", "dealer_id": "D1",
                "post_user": "U1", "visit_date": "2025-08-01",
                "latitude": HERE[0], "longitude": HERE[1],
            }

    monkeypatch.setattr(decoy_db, "get_decoy_store", lambda: Decoys())
    found = run(
        upload_url="decoy://900000044",
        url_store=FakeUrls({"decoy://900000043": "img_upload", "decoy://900000044": "img_upload"}),
    )

    assert [one.source_url for one in found.candidates] == ["decoy://900000043"]
    assert found.candidates[0].same_image is True
    assert found.candidates[0].dealer_id == "D1"


# --- the match numbers ---------------------------------------------------------------


def test_the_match_numbers_are_derived_from_the_visit_rows():
    found = run(
        visit_db=FakeVisits([visit("s3://a.jpg", date="2025-07-11", dealer="D2", user="U2")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a"}),
    )
    one = found.candidates[0]

    assert one.days_apart == 21
    assert one.same_dealer is False
    assert one.same_user is False


def test_unknown_is_not_no():
    """A photograph reused across two dealers is a finding; a photograph whose
    visit row could not be read is not, and three-state is what keeps them
    apart."""
    found = run(
        visit_db=FakeVisits([visit("s3://a.jpg", dealer="", user="")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a"}),
    )

    assert found.candidates[0].same_dealer is None
    assert found.candidates[0].same_user is None


# --- the bound ----------------------------------------------------------------------


def test_candidate_max_bounds_the_list_and_says_what_it_dropped():
    """The cap that actually bounds the bill. Silent truncation would read as
    "these are all of them"."""
    rows = [visit(f"s3://n{i}.jpg") for i in range(30)]
    found = run(
        visit_db=FakeVisits(rows),
        settings=settings(candidate_same_dealer=30, candidate_max=5),
        url_store=FakeUrls({f"s3://n{i}.jpg": f"img_{i}" for i in range(30)}),
    )

    assert len(found.candidates) == 5
    assert any("CANDIDATE_MAX=5" in gap for gap in found.gaps)


def test_the_indexes_are_one_based_and_contiguous():
    """The model names one of these numbers, and `judgement._named` looks it up."""
    found = run(
        visit_db=FakeVisits([visit(f"s3://n{i}.jpg") for i in range(3)]),
        url_store=FakeUrls({f"s3://n{i}.jpg": f"img_{i}" for i in range(3)}),
    )

    assert [one.index for one in found.candidates] == [1, 2, 3]


# --- when a store will not answer ------------------------------------------------------


def test_a_store_that_fails_is_a_named_gap_and_not_an_exception():
    """A thin list is a reported thin list rather than a lost verdict."""
    class Broken:
        def site_visits(self, *args, **kwargs):
            raise RuntimeError("dealerhistory is unreachable")

        def details_for_urls(self, urls):
            return {}

    found = run(visit_db=Broken())

    assert found.candidates == []
    assert any("could not be read" in gap for gap in found.gaps)


def test_a_store_read_that_raises_is_a_read_error():
    """A store that could not answer is work not done, and says so apart from the gaps."""
    from app.core.record_db import RecordDatabaseError

    class Down(FakeScenes):
        def get_many(self, image_ids):
            raise RecordDatabaseError("the record database is down")

    found = run(
        visit_db=FakeVisits([visit("s3://a.jpg")]),
        url_store=FakeUrls({"s3://a.jpg": "img_a"}),
        scene_store=Down(),
    )

    assert found.read_errors
    assert any("questionnaires" in gap for gap in found.gaps)


def test_no_visits_nearby_is_a_gap_not_a_read_error():
    """Thin evidence is a verdict, not a failure to retry."""
    from app.core.dealer_area import AreaSearchError

    class NothingNearby(FakeVisits):
        def site_visits(self, dealer_id, limit=0, **kwargs):
            raise AreaSearchError("There are no visits nearby")

    found = run(visit_db=NothingNearby())

    assert found.gaps
    assert found.read_errors == []


def test_missing_opencv_is_not_a_read_error(monkeypatch):
    """A missing install is a standing condition; retrying never fixes it."""
    monkeypatch.setattr("app.core.near_copy.available", lambda: False)

    found = run(settings=settings(near_copy_enabled=True))

    assert any("OpenCV" in gap for gap in found.gaps)
    assert found.read_errors == []


# --- only one kind of account ------------------------------------------------------


class KindDb:
    """A visit table that answers `dealers_of_kind` and nothing else."""

    def __init__(self, allowed, fails=False):
        self.allowed = set(allowed)
        self.fails = fails

    def dealers_of_kind(self, dealer_ids, account_type_id):
        if self.fails:
            raise RuntimeError("dealer_master went away")
        return {d for d in dealer_ids if d in self.allowed}


def _picked(index, dealer):
    from app.core.candidates import Candidate

    return Candidate(index=index, source_url=f"s3://c{index}.jpg",
                     image_id=f"img-{index}", dealer_id=dealer)


def test_candidates_are_narrowed_to_one_account_kind():
    from app.core.candidates import _of_kind

    gaps = []
    kept = _of_kind(
        [_picked(1, "IHB1"), _picked(2, "MASON1"), _picked(3, "IHB2")],
        10, KindDb({"IHB1", "IHB2"}), gaps,
    )

    assert [one.dealer_id for one in kept] == ["IHB1", "IHB2"]
    # Counted, not dropped quietly: "nothing to compare against" and "eleven, all
    # of them masons" are different facts about one upload.
    assert any("not of the kind" in gap for gap in gaps)


def test_a_candidate_with_no_account_is_dropped():
    """It cannot be shown to be of the wanted kind, and letting it through would
    put the filter's weakest case in front of the model as though it passed."""
    from app.core.candidates import _of_kind

    kept = _of_kind([_picked(1, "IHB1"), _picked(2, None)], 10, KindDb({"IHB1"}), [])
    assert [one.dealer_id for one in kept] == ["IHB1"]


def test_no_kind_asked_for_keeps_everything():
    from app.core.candidates import _of_kind

    everything = [_picked(1, "A"), _picked(2, "B")]
    assert _of_kind(everything, 0, KindDb(set()), []) == everything
    assert _of_kind(everything, None, KindDb(set()), []) == everything


def test_a_failed_lookup_keeps_the_candidates_and_says_so():
    """Losing every candidate because `dealer_master` was briefly unreachable
    would turn an outage into a page of `no_evidence` verdicts that read as
    findings."""
    from app.core.candidates import _of_kind

    gaps = []
    everything = [_picked(1, "A"), _picked(2, "B")]

    assert _of_kind(everything, 10, KindDb(set(), fails=True), gaps) == everything
    assert any("could not be read" in gap for gap in gaps)


def test_a_look_alike_from_another_account_survives_the_cap():
    """The routine sources -- the account's own visits, the nearest dates, the
    circle -- can fill CANDIDATE_MAX on their own once the corpus is full. The
    look-alike from far away is the one that finds a photograph reused on
    another account, so it is never what the cap cuts first."""
    rows = [visit(f"s3://n{i}.jpg") for i in range(6)]
    vectors = FakeVectors(
        vectors={"img_upload": [1.0, 0.0], "img_far": [0.99, 0.01]},
        hits=[
            ("img_upload", 1.0, {"source_url": "s3://upload.jpg"}),
            ("img_far", 0.97, {"source_url": "s3://faraway.jpg"}),
        ],
    )
    found = run(
        visit_db=FakeVisits(rows),
        vector_store=vectors,
        settings=settings(candidate_same_dealer=6, candidate_max=3),
        url_store=FakeUrls({f"s3://n{i}.jpg": f"img_{i}" for i in range(6)}),
    )
    assert len(found.candidates) == 3
    assert found.candidates[0].image_id == "img_far"
    assert found.candidates[0].buckets == ["nearest_match"]


# --- the uploading employee's own photos -------------------------------------------


class UserVisits(FakeVisits):
    """The visit table, also answering which links one employee filed."""

    def __init__(self, links, **kwargs):
        super().__init__(**kwargs)
        self.links = list(links)

    def links_by_user(self, post_user, limit=5000):
        self.calls.append(("links_by_user", post_user))
        return list(self.links)


def _employee_world():
    urls = FakeUrls({"s3://u1.jpg": "img_u1", "s3://u2.jpg": "img_u2", "s3://u3.jpg": "img_u3",
                     "s3://u4.jpg": "img_u4", "s3://again.jpg": "img_upload"})
    vectors = FakeVectors({"img_upload": [1.0, 0.0], "img_u1": [0.9, 0.1], "img_u2": [0.0, 1.0],
                           "img_u3": [0.99, 0.01], "img_u4": [0.6, 0.4]})
    visits = UserVisits(["s3://u1.jpg", "s3://u2.jpg", "s3://u3.jpg", "s3://u4.jpg",
                         "s3://upload.jpg", "s3://again.jpg"])
    return visits, urls, vectors


def test_the_uploaders_own_closest_photos_are_compared():
    """The employee filing the visit is the likeliest to reuse one of their own."""
    visits, urls, vectors = _employee_world()
    found = run(visit_db=visits, url_store=urls, vector_store=vectors, same_user_matches=2)

    mine = [one for one in found.candidates if SAME_USER_BUCKET in one.buckets]
    assert [one.image_id for one in mine] == ["img_u3", "img_u1"]
    assert ("links_by_user", "U1") in visits.calls
    # Ahead of the routine buckets, so CANDIDATE_MAX cannot cut them.
    first_routine = min((found.candidates.index(one) for one in found.candidates
                         if set(one.buckets) & {"same_dealer", "nearest_date", "nearest_place"}),
                        default=len(found.candidates))
    assert all(found.candidates.index(one) < first_routine for one in mine)


def test_the_upload_and_its_own_file_are_not_its_own_look_alikes():
    visits, urls, vectors = _employee_world()
    found = run(visit_db=visits, url_store=urls, vector_store=vectors, same_user_matches=10)
    mine = {one.image_id for one in found.candidates if SAME_USER_BUCKET in one.buckets}
    assert mine == {"img_u1", "img_u2", "img_u3", "img_u4"}


def test_no_employee_or_a_setting_of_zero_picks_none_of_theirs():
    visits, urls, vectors = _employee_world()
    assert not any(SAME_USER_BUCKET in one.buckets for one in run(
        visit_db=visits, url_store=urls, vector_store=vectors, same_user_matches=0).candidates)
    assert not any(SAME_USER_BUCKET in one.buckets for one in run(
        visit_db=visits, url_store=urls, vector_store=vectors, post_user=None,
        same_user_matches=3).candidates)


def test_a_store_that_scores_a_set_itself_is_asked_to():
    visits, urls, vectors = _employee_world()
    asked = []

    def nearest_among(vector, ids, top_k):
        asked.append((sorted(ids), top_k))
        return [("img_u4", 0.8, {})]

    vectors.nearest_among = nearest_among
    found = run(visit_db=visits, url_store=urls, vector_store=vectors, same_user_matches=1)
    assert asked == [(["img_u1", "img_u2", "img_u3", "img_u4"], 1)]
    assert [one.image_id for one in found.candidates if SAME_USER_BUCKET in one.buckets] == ["img_u4"]


# --- a candidate whose link left the CRM -------------------------------------------

OLD = "https://example.invalid/old.png"
OLD2 = "https://example.invalid/old-2.png"
NEW = "https://example.invalid/new.png"
REFILED = 14143680


class RecordVectors(FakeVectors):
    """The vector store, also answering `get` -- our own record of a photograph.

    `records` answers per id; anything else gets `record`."""

    def __init__(self, record=None, raises=False, records=None, **kwargs):
        super().__init__(**kwargs)
        self.record = record
        self.records = dict(records or {})
        self.raises = raises
        self.got = []

    def get(self, doc_id):
        self.got.append(doc_id)
        if self.raises:
            raise RuntimeError("the vector store went away")
        return self.records.get(doc_id, self.record)


class KindVisits(FakeVisits):
    """Every account of the wanted kind, and each visit's current photo link by
    its key -- `links_of`, answering from `links` or failing."""

    def __init__(self, rows=(), details=None, links=None, links_raise=False, details_raise=False):
        super().__init__(rows=rows, details=details)
        self.links = dict(links or {})
        self.links_raise = links_raise
        self.details_raise = details_raise

    def dealers_of_kind(self, dealer_ids, account_type_id):
        return set(dealer_ids)

    def details_for_urls(self, urls):
        if self.details_raise:
            self.calls.append(("details_for_urls", tuple(urls)))
            raise RuntimeError("the CRM went away")
        return super().details_for_urls(urls)

    def links_of(self, dh_ids):
        self.calls.append(("links_of", tuple(dh_ids)))
        if self.links_raise:
            raise RuntimeError("the CRM went away")
        return {int(one): self.links[int(one)] for one in dh_ids if int(one) in self.links}


def _overwritten(record=None, raises=False, details=None, links=None, records=None,
                 visit_db=None, extra=False, **overrides):
    """One candidate, OLD, found by the match bucket with its link on no CRM row,
    and the visit our record names re-filed with NEW. `extra` adds a second, OLD2."""
    hits = [
        ("img_upload", 1.0, {"source_url": "s3://upload.jpg"}),
        ("img-old", 0.97, {"source_url": OLD}),
    ]
    urls = {OLD: "img-old"}
    if extra:
        hits.append(("img-old-2", 0.96, {"source_url": OLD2}))
        urls[OLD2] = "img-old-2"
    vectors = RecordVectors(
        record=record,
        raises=raises,
        records=records,
        vectors={"img_upload": [1.0, 0.0], "img-old": [0.99, 0.01], "img-old-2": [0.98, 0.02]},
        hits=hits,
    )
    if visit_db is None:
        visit_db = KindVisits(details=details, links={REFILED: NEW} if links is None else links)
    kwargs = dict(
        vector_store=vectors,
        visit_db=visit_db,
        url_store=FakeUrls(urls),
        account_type_id=10,
        dealer_id="D9",
        post_user="1394",
    )
    kwargs.update(overrides)
    gaps_found = run(**kwargs)
    return gaps_found, vectors


FILED = {
    "source_url": OLD,
    "dh_id": REFILED,
    "dealer_id": "233039047",
    "post_user": "1394",
    "visit_date": "2026-11-05",
    "latitude": 22.5807569,
    "longitude": 88.4817568,
}

RESCUED = "read from our own record"
UNREADABLE = "our own record of them could not be read"


def _notes(found, words):
    return [gap for gap in found.gaps if words in gap]


def test_a_candidate_whose_link_left_the_crm_keeps_its_visit_from_our_record():
    found, _ = _overwritten(record=dict(FILED))

    assert [one.image_id for one in found.candidates] == ["img-old"]
    one = found.candidates[0]
    assert one.dealer_id == "233039047"
    assert one.post_user == "1394"
    assert one.same_user is True
    assert one.same_dealer is False
    assert one.distance_m is not None
    assert _notes(found, RESCUED) == [
        "1 candidate(s) are no longer on any CRM visit -- the visit was filed again with "
        "another photo -- so their visit was read from our own record of them"
    ]


def test_a_rescued_candidate_carries_the_visit_key_of_our_record():
    found, _ = _overwritten(record=dict(FILED))

    assert [one.dh_id for one in found.candidates] == [REFILED]


def test_our_record_without_an_ihb_does_not_rescue_a_candidate():
    record = dict(FILED)
    del record["dealer_id"]
    found, _ = _overwritten(record=record)

    assert found.candidates == []


def test_a_vector_store_that_cannot_be_read_leaves_the_candidate_as_it_was():
    found, _ = _overwritten(raises=True)

    assert found.candidates == []
    assert len(_notes(found, UNREADABLE)) == 1
    assert _notes(found, RESCUED) == []


def test_a_vector_store_that_raises_is_not_asked_again_in_the_same_check():
    found, vectors = _overwritten(raises=True, extra=True)

    assert len(vectors.got) == 1
    assert len(_notes(found, UNREADABLE)) == 1


def test_a_candidate_the_crm_still_has_is_not_read_from_our_record():
    found, vectors = _overwritten(
        record=dict(FILED), details={OLD: visit(OLD, dealer="CRM1", user="U7")}
    )

    assert vectors.got == []
    assert [one.dealer_id for one in found.candidates] == ["CRM1"]


def test_a_candidate_that_came_with_its_crm_visit_is_not_read_from_our_record():
    """The account's own visits arrive with their row attached, so they are never
    looked up -- and a link never looked up has not been found missing."""
    own = "https://example.invalid/own.png"

    def gathered(vectors):
        return run(
            visit_db=KindVisits(rows=[visit(own, dealer="D1", user="U1")]),
            url_store=FakeUrls({own: "img-own"}),
            vector_store=vectors,
            account_type_id=0,
        )

    plain = gathered(FakeVectors(vectors={"img_upload": [1.0, 0.0], "img-own": [0.9, 0.1]}))
    vectors = RecordVectors(
        record={"source_url": own, "dh_id": 5, "dealer_id": "D1", "post_user": "U1",
                "visit_date": "2025-07-01", "latitude": 22.60, "longitude": 88.40},
        vectors={"img_upload": [1.0, 0.0], "img-own": [0.9, 0.1]},
    )
    found = gathered(vectors)

    assert vectors.got == []
    assert _notes(found, RESCUED) == []
    assert [one.distance_m for one in found.candidates] == [
        one.distance_m for one in plain.candidates
    ]


def test_a_retry_of_the_uploads_own_visit_is_not_rescued_onto_it(monkeypatch):
    """Filing the same visit again overwrites its link with the retry's. The old
    link's record names the upload's own visit, and reading it back would make the
    retry a repeat of its own photograph -- what `_previous_filings`' `dh_id <> %s`
    already refuses to say."""
    import app.core.candidates as candidates

    monkeypatch.setattr(candidates, "_previous_filings", lambda *args: [])
    same = "s3://old-same-bytes.jpg"
    vectors = RecordVectors(
        record={"source_url": same, "dh_id": 77, "dealer_id": "D1", "post_user": "U1",
                "visit_date": "2025-08-01", "latitude": HERE[0], "longitude": HERE[1]},
        vectors={"img_upload": [1.0, 0.0]},
    )
    found = run(
        visit_db=KindVisits(links={77: "s3://upload.jpg"}),
        url_store=FakeUrls({same: "img_upload", "s3://upload.jpg": "img_upload"}),
        vector_store=vectors,
        account_type_id=10,
        dh_id=77,
    )

    assert found.duplicates == []
    assert found.candidates == []
    assert _notes(found, RESCUED) == []


def test_a_visit_the_crm_removed_is_not_rescued():
    """A removed decoy or a deleted test visit: its key is on no CRM row."""
    found, _ = _overwritten(record=dict(FILED), links={})

    assert found.candidates == []
    assert _notes(found, RESCUED) == []


def test_a_visit_that_still_carries_the_candidates_link_is_not_rescued():
    found, _ = _overwritten(record=dict(FILED), links={REFILED: OLD})

    assert found.candidates == []


def test_our_record_without_a_visit_key_does_not_rescue_a_candidate():
    record = dict(FILED)
    del record["dh_id"]
    found, _ = _overwritten(record=record)

    assert found.candidates == []


def test_our_record_of_another_link_does_not_rescue_a_candidate():
    """The record is keyed by the image's content, not its link: it can name the
    visit another copy of the same bytes was filed on."""
    found, _ = _overwritten(record=dict(FILED, source_url="https://example.invalid/other.png"))

    assert found.candidates == []


def test_the_visits_are_checked_in_one_read_by_their_key():
    visits = KindVisits(links={REFILED: NEW, 999: NEW})
    found, _ = _overwritten(
        visit_db=visits, extra=True,
        records={"img-old": dict(FILED), "img-old-2": dict(FILED, source_url=OLD2, dh_id=999)},
    )

    assert [call for call in visits.calls if call[0] == "links_of"] == [
        ("links_of", (REFILED, 999))
    ]
    assert sorted(one.dh_id for one in found.candidates) == [999, REFILED]


def test_a_visit_table_that_cannot_say_the_current_links_rescues_nothing():
    found, _ = _overwritten(
        record=dict(FILED), visit_db=KindVisits(links={REFILED: NEW}, links_raise=True)
    )

    assert found.candidates == []
    assert len(_notes(found, UNREADABLE)) == 1
    assert _notes(found, RESCUED) == []


def test_visit_rows_that_could_not_be_read_are_not_misses():
    found, vectors = _overwritten(
        record=dict(FILED), visit_db=KindVisits(links={REFILED: NEW}, details_raise=True)
    )

    assert vectors.got == []
    assert _notes(found, RESCUED) == []
    assert _notes(found, UNREADABLE) == []
