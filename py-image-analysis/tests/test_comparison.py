"""Two photographs scored against each other, and the verdict that comes back.

Over fakes: the URL log, the vector store and the visit table are injected,
because most of what is worth asserting is *what does not happen*. Nothing may be
downloaded, nothing embedded, and a photograph nobody has ingested must come back
`not_comparable` rather than as a low score -- "we have not read it" and "it looks
nothing like the other one" are different answers and only one of them is a
finding.
"""
import pytest

from app.config import Settings
from app.core.comparison import (
    BANDS,
    ComparisonError,
    VERDICTS,
    compare_pair,
    verdict_for,
)
from app.core.visit_db import VisitDetail

LEFT = "https://example.invalid/left.png"
RIGHT = "https://example.invalid/right.png"


def settings_with(**overrides):
    base = {
        "comparison_same_threshold": 0.95,
        "comparison_place_threshold": 0.90,
        "comparison_close_threshold": 0.75,
    }
    base.update(overrides)
    return Settings(**base)


class FakeUrlStore:
    def __init__(self, mapping):
        self._mapping = dict(mapping)
        self.calls = 0

    def image_ids_for_urls(self, urls):
        self.calls += 1
        return {url: self._mapping[url] for url in urls if url in self._mapping}


class FakeVectorStore:
    def __init__(self, vectors):
        self._vectors = dict(vectors)
        self.calls = 0
        self.asked = []

    def get_vectors(self, doc_ids):
        self.calls += 1
        self.asked.append(set(doc_ids))
        return {i: self._vectors[i] for i in doc_ids if i in self._vectors}


class FakeVisitDb:
    def __init__(self, details=None, error=None):
        self._details = dict(details or {})
        self._error = error
        self.calls = 0

    def details_for_urls(self, urls):
        self.calls += 1
        if self._error:
            raise self._error
        return {url: self._details[url] for url in urls if url in self._details}


def visit(url, day="2026-08-01", lat=22.5726, lon=88.3639, dealer="D1", user="U1"):
    return VisitDetail(
        source_url=url,
        visit_date=day,
        entry_timestamp=f"{day} 09:00:00",
        latitude=lat,
        longitude=lon,
        dealer_id=dealer,
        post_user=user,
    )


def compare(left_vector, right_vector, *, details=None, visit_error=None, **overrides):
    """Compare two photographs whose stored readings are given directly."""
    return compare_pair(
        LEFT,
        RIGHT,
        settings=settings_with(**overrides),
        url_store=FakeUrlStore({LEFT: "img-left", RIGHT: "img-right"}),
        vector_store=FakeVectorStore({"img-left": left_vector, "img-right": right_vector}),
        visit_db=FakeVisitDb(details, visit_error),
    )


# --- the bands -----------------------------------------------------------------


def test_the_verdict_vocabulary_and_the_bands_line_up():
    """A band naming a verdict the vocabulary does not list is unreachable."""
    words = {key for key, _, _ in VERDICTS}
    assert {name for name, _ in BANDS} <= words
    assert "different" in words and "not_comparable" in words


def test_the_bands_are_read_strongest_first():
    """A mis-set threshold must not make a band unreachable: first bar cleared wins."""
    assert [name for name, _ in BANDS] == ["same_photo", "same_place", "close"]


@pytest.mark.parametrize(
    "score,expected",
    [
        (1.0, "same_photo"),
        (0.96, "same_photo"),
        (0.95, "same_photo"),
        (0.9499, "same_place"),
        (0.90, "same_place"),
        (0.8999, "close"),
        (0.75, "close"),
        (0.7499, "different"),
        (0.0, "different"),
    ],
)
def test_the_bar_a_score_clears(score, expected):
    """Inclusive at each bar, so 0.95 is the same photograph and not the place."""
    verdict, _ = verdict_for(score, settings_with())
    assert verdict == expected


def test_no_similarity_is_not_comparable_and_carries_no_bar():
    """The distinction the whole module exists to keep: absent is not different."""
    verdict, bar = verdict_for(None, settings_with())
    assert verdict == "not_comparable"
    assert bar is None


def test_the_bars_are_settings_not_constants():
    verdict, bar = verdict_for(0.80, settings_with(comparison_same_threshold=0.5))
    assert verdict == "same_photo"
    assert bar == 0.5


# --- comparing ------------------------------------------------------------------


def test_two_identical_readings_are_the_same_photograph():
    result = compare([1.0, 0.0, 0.0], [1.0, 0.0, 0.0])
    assert result.similarity == pytest.approx(1.0)
    assert result.verdict == "same_photo"
    assert result.label == "The same photograph"
    assert result.tone == "flagged"
    assert result.comparable is True
    assert result.bar == 0.95


def test_two_unrelated_readings_are_different():
    result = compare([1.0, 0.0, 0.0], [0.0, 1.0, 0.0])
    assert result.similarity == pytest.approx(0.0)
    assert result.verdict == "different"


def test_a_negative_dot_product_clamps_to_zero_rather_than_going_negative():
    """The scale every search here reports on is [0, 1]."""
    result = compare([1.0, 0.0], [-1.0, 0.0])
    assert result.similarity == 0.0
    assert result.verdict == "different"


def test_the_reading_is_normalised_rather_than_assumed_to_be_unit_length():
    """A vector written by an older client is not this function's to trust."""
    result = compare([3.0, 0.0, 0.0], [7.0, 0.0, 0.0])
    assert result.similarity == pytest.approx(1.0)


def test_nothing_is_embedded_downloaded_or_probed():
    """The whole cost claim: two local lookups and a dot product."""
    urls = FakeUrlStore({LEFT: "img-left", RIGHT: "img-right"})
    vectors = FakeVectorStore({"img-left": [1.0, 0.0], "img-right": [1.0, 0.0]})
    visits = FakeVisitDb({})
    result = compare_pair(
        LEFT, RIGHT,
        settings=settings_with(), url_store=urls, vector_store=vectors, visit_db=visits,
    )
    assert urls.calls == 1
    assert vectors.calls == 1
    assert visits.calls == 1
    assert result.cost_usd == 0.0
    assert "stored image vectors" in result.method


def test_comparing_a_photograph_with_itself_answers_rather_than_erroring():
    """It is how a reviewer checks the screen is telling the truth."""
    result = compare_pair(
        LEFT, LEFT,
        settings=settings_with(),
        url_store=FakeUrlStore({LEFT: "img-left"}),
        vector_store=FakeVectorStore({"img-left": [1.0, 0.0]}),
        visit_db=FakeVisitDb({}),
    )
    assert result.similarity == pytest.approx(1.0)
    assert result.verdict == "same_photo"


# --- when it cannot be answered -------------------------------------------------


def test_a_photograph_never_ingested_is_not_comparable_not_different():
    result = compare_pair(
        LEFT, RIGHT,
        settings=settings_with(),
        url_store=FakeUrlStore({LEFT: "img-left"}),          # RIGHT is absent
        vector_store=FakeVectorStore({"img-left": [1.0, 0.0]}),
        visit_db=FakeVisitDb({}),
    )
    assert result.verdict == "not_comparable"
    assert result.similarity is None
    assert result.comparable is False
    assert any("second photograph has never been added" in r for r in result.reasons)


def test_an_ingested_photograph_with_no_stored_reading_says_so_differently():
    """Ingested but unreadable is a different sentence from never ingested."""
    result = compare_pair(
        LEFT, RIGHT,
        settings=settings_with(),
        url_store=FakeUrlStore({LEFT: "img-left", RIGHT: "img-right"}),
        vector_store=FakeVectorStore({"img-left": [1.0, 0.0]}),   # no img-right
        visit_db=FakeVisitDb({}),
    )
    assert result.verdict == "not_comparable"
    assert any("stored reading is missing" in r for r in result.reasons)


def test_two_readings_of_different_widths_cannot_be_compared():
    """What an EMBEDDING_DIMENSION change leaves behind. Scoring it 0 would lie."""
    result = compare([1.0, 0.0, 0.0], [1.0, 0.0])
    assert result.verdict == "not_comparable"
    assert result.similarity is None
    assert any("different widths" in r for r in result.reasons)


def test_a_zero_length_reading_is_not_comparable():
    result = compare([0.0, 0.0], [1.0, 0.0])
    assert result.verdict == "not_comparable"


def test_a_blank_link_is_refused():
    with pytest.raises(ComparisonError):
        compare_pair("", RIGHT, settings=settings_with())


# --- what the visit table adds --------------------------------------------------


def test_the_two_visits_supply_the_dates_the_distance_and_the_gap():
    details = {
        LEFT: visit(LEFT, day="2026-08-01", lat=22.5726, lon=88.3639),
        # Roughly 111 m north.
        RIGHT: visit(RIGHT, day="2026-08-11", lat=22.5736, lon=88.3639),
    }
    result = compare([1.0, 0.0], [1.0, 0.0], details=details)
    assert result.left_visit_date == "2026-08-01"
    assert result.right_visit_date == "2026-08-11"
    assert result.days_apart == 10
    assert result.distance_m == pytest.approx(111, abs=3)
    assert result.same_dealer is True
    assert result.same_user is True
    assert result.dealer_id == "D1"


def test_two_dealers_on_one_photograph_is_reported_and_leaves_dealer_unset():
    """Picking either account would misfile the row, so neither is picked."""
    details = {
        LEFT: visit(LEFT, dealer="D1", user="U1"),
        RIGHT: visit(RIGHT, dealer="D2", user="U2"),
    }
    result = compare([1.0, 0.0], [1.0, 0.0], details=details)
    assert result.same_dealer is False
    assert result.same_user is False
    assert result.dealer_id is None
    assert "two different dealers" in result.message


def test_a_missing_visit_row_is_silence_rather_than_disagreement():
    """None, not False: an unreadable visit is not two different accounts."""
    result = compare([1.0, 0.0], [1.0, 0.0], details={LEFT: visit(LEFT)})
    assert result.same_dealer is None
    assert result.same_user is None
    assert result.days_apart is None
    assert result.distance_m is None


def test_a_visit_with_no_fix_has_no_distance_but_still_has_its_date():
    details = {
        LEFT: visit(LEFT, day="2026-08-01", lat=None, lon=None),
        RIGHT: visit(RIGHT, day="2026-08-03"),
    }
    result = compare([1.0, 0.0], [1.0, 0.0], details=details)
    assert result.distance_m is None
    assert result.days_apart == 2


def test_an_unreachable_visit_table_costs_the_context_not_the_verdict():
    """The similarity is the answer; the visit row is what makes it legible."""
    result = compare([1.0, 0.0], [1.0, 0.0], visit_error=RuntimeError("MySQL is down"))
    assert result.verdict == "same_photo"
    assert result.similarity == pytest.approx(1.0)
    assert any("visit table could not be read" in r for r in result.reasons)


def test_the_dealer_can_be_given_rather_than_derived():
    result = compare_pair(
        LEFT, RIGHT,
        dealer_id="  D9 ",
        settings=settings_with(),
        url_store=FakeUrlStore({LEFT: "img-left", RIGHT: "img-right"}),
        vector_store=FakeVectorStore({"img-left": [1.0, 0.0], "img-right": [1.0, 0.0]}),
        visit_db=FakeVisitDb({LEFT: visit(LEFT, dealer="D1"), RIGHT: visit(RIGHT, dealer="D1")}),
    )
    # What the caller said wins over what the visits agree on.
    assert result.dealer_id == "D9"


# --- the sentence a reviewer reads ----------------------------------------------


def test_the_message_names_no_id_no_column_and_no_vector():
    """The Verdict screen shows this and two pictures. It must read as English."""
    details = {LEFT: visit(LEFT, day="2026-08-01"), RIGHT: visit(RIGHT, day="2026-08-01")}
    result = compare([1.0, 0.0], [1.0, 0.0], details=details)
    lowered = result.message.lower()
    for forbidden in ("image_id", "img-", "vector", "cosine", "sha256", "namespace", "select"):
        assert forbidden not in lowered, f"{forbidden!r} leaked into {result.message!r}"
    assert "100% alike" in result.message
    assert "same day" in result.message


def test_the_message_says_which_bar_was_cleared():
    result = compare([1.0, 0.0], [1.0, 0.0])
    assert "95% bar" in result.message


def test_a_different_verdict_says_it_fell_below_the_bar():
    result = compare([1.0, 0.0], [0.0, 1.0])
    assert "below the 75% bar" in result.message


def test_the_fe_filter_narrows_to_the_uploading_employee():
    """The Detection box's FE pick: the uploader, `left_post_user`, as Employees counts it."""
    from app.core.comparison_record import ComparisonRecordStore

    where, params = ComparisonRecordStore._where(post_user=" E123 ")
    assert "left_post_user = %s" in where and params == ["E123"]
    where, params = ComparisonRecordStore._where(dealer_id="2331", post_user="E123")
    assert " AND " in where and params == ["2331%", "E123"]
    assert ComparisonRecordStore._where(post_user="  ") == ("", [])
