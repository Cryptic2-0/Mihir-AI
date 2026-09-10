"""The brand rollup: the corpus counted, and the declared brand set beside it.

The aggregate runs against the real record tables rather than a fake, for the
reason the conftest gives about the other logs: what is worth testing is that a
semicolon-joined cell survives the round trip, that the `GROUP BY` collapses
distinct answers rather than rows, and that a `SMALLINT` flag comes back as a
bool on both backends. A fake would test the fake.
"""
import pytest

from app.core.brand_rollup import dealer_brands, observed_rollup
from app.core.scene_record import join_list
from app.core.visit_db import DealerProfile, VisitDetail


def put(
    store,
    image_id,
    brands=(),
    own=False,
    competitor=False,
    text=True,
    created="2026-08-01 09:00:00",
    subject="dealer_shop_exterior",
):
    """One scene row, with `brands_visible` written the way the store writes it."""
    store.put({
        "image_id": image_id,
        "created_at": created,
        "brands_visible": join_list(list(brands)),
        "own_brand_visible": own,
        "competitor_brand_visible": competitor,
        "text_present": text,
        "scene": subject,
        "primary_subject": subject,
    })


# --- the aggregate ------------------------------------------------------------


def test_four_spellings_of_one_brand_are_one_number(scene_records, record_tables):
    """The whole point. Read raw these are four brands.

    `SHYAM STEEL` (76 real rows), `Shyam Steel` (18), `SHYAM` (3) and a longer
    transcription are one company.
    """
    put(scene_records, "i1", ["SHYAM STEEL"], own=True)
    put(scene_records, "i2", ["Shyam Steel"], own=True)
    put(scene_records, "i3", ["SHYAM"], own=True)
    put(scene_records, "i4", ["Shyam steel tmt 500d"], own=True)

    rollup = observed_rollup(db=record_tables)
    assert rollup.images == 4
    assert rollup.images_with_brand == 4
    assert [(count.key, count.images) for count in rollup.brands] == [("shyam_steel", 4)]
    assert rollup.categories["own"] == 4
    assert rollup.unmatched_images == 0


def test_share_is_against_every_image_read_not_only_the_branded_ones():
    """Documented deliberately: the other denominator inflates every brand.

    Most of this corpus has no legible signboard in it at all, so a share
    computed over the branded subset would report a brand as several times
    commoner than it is.
    """
    from app.core.brand_rollup import BrandCount

    count = BrandCount(key="shyam_steel", display="Shyam Steel", category="own",
                       source="corpus", images=3)
    assert count.to_dict(total=12)["share"] == pytest.approx(0.25)
    # And a zero total does not divide.
    assert count.to_dict(total=0)["share"] == 0.0


def test_a_multi_brand_signboard_counts_once_per_category_and_once_per_brand(
    scene_records, record_tables
):
    put(scene_records, "i1", ["SHYAM STEEL", "UltraTech"], own=True, competitor=True)
    rollup = observed_rollup(db=record_tables)
    assert rollup.images == 1
    assert {count.key for count in rollup.brands} == {"shyam_steel", "ultratech"}
    assert rollup.categories["own"] == 1
    assert rollup.categories["cement"] == 1
    assert rollup.categories["steel"] == 0


def test_the_unmatched_tail_is_reported_with_its_spelling(scene_records, record_tables):
    """These are real: TOPCEM (8 rows), adani (7), SDC (4), AWESOME (3)."""
    put(scene_records, "i1", ["TOPCEM"])
    put(scene_records, "i2", ["TOPCEM"])
    put(scene_records, "i3", ["AWESOME"])
    put(scene_records, "i4", ["SHYAM STEEL"], own=True)

    rollup = observed_rollup(db=record_tables)
    assert rollup.unmatched_images == 3
    assert rollup.unmatched[0] == {"text": "TOPCEM", "images": 2}
    assert {row["text"] for row in rollup.unmatched} == {"TOPCEM", "AWESOME"}
    # The tail does not become a brand.
    assert [count.key for count in rollup.brands] == ["shyam_steel"]


def test_a_generic_word_is_neither_a_brand_nor_silently_dropped(scene_records, record_tables):
    """`TMT` alone was read three times off boards whose name was illegible."""
    put(scene_records, "i1", ["TMT"])
    rollup = observed_rollup(db=record_tables)
    assert rollup.brands == []
    assert rollup.images_with_brand == 0
    # It is in the tail, where someone can see it and decide.
    assert rollup.unmatched_images == 1
    assert rollup.unmatched == [{"text": "TMT", "images": 1}]


def test_an_image_with_no_brand_still_counts_in_the_total(scene_records, record_tables):
    put(scene_records, "i1", [], text=False)
    put(scene_records, "i2", ["SHYAM STEEL"], own=True)
    rollup = observed_rollup(db=record_tables)
    assert rollup.images == 2
    assert rollup.images_with_brand == 1
    assert rollup.images_with_text == 1


def test_the_flag_and_the_transcription_disagreeing_is_reported_both_ways(
    scene_records, record_tables
):
    """Two different questions about one photograph, and neither is an error.

    `own_brand_visible` asks whether Shyam Steel is anywhere in the image, and a
    logo on a shutter with no legible wordmark makes it true while the
    transcription reads nothing. Measured on the real corpus: 3 images.
    """
    put(scene_records, "i1", [], own=True)                      # flag, no name
    put(scene_records, "i2", ["SHYAM STEEL"], own=False)        # name, no flag
    put(scene_records, "i3", ["SHYAM STEEL"], own=True)         # both agree

    rollup = observed_rollup(db=record_tables)
    assert rollup.own_flag_images == 2
    assert rollup.own_flag_without_name == 1
    assert rollup.name_without_own_flag == 1


def test_incidental_names_are_bucketed_rather_than_left_in_the_tail(
    scene_records, record_tables
):
    """`motorola` appears on 34 real images. It is a watermark, not a competitor."""
    put(scene_records, "i1", ["motorola"])
    put(scene_records, "i2", ["REDMI"])
    rollup = observed_rollup(db=record_tables)
    assert rollup.categories["incidental"] == 2
    assert rollup.categories["steel"] == 0
    assert rollup.unmatched_images == 0
    assert {count.key for count in rollup.brands} == {"motorola", "xiaomi"}


def test_the_window_and_the_subject_filter(scene_records, record_tables):
    put(scene_records, "i1", ["SHYAM STEEL"], own=True, created="2026-07-01 09:00:00")
    put(scene_records, "i2", ["UltraTech"], created="2026-08-01 09:00:00")
    put(scene_records, "i3", ["ACC"], created="2026-08-01 09:00:00", subject="road_or_street")

    august = observed_rollup(date_from="2026-08-01", db=record_tables)
    assert august.images == 2
    assert {count.key for count in august.brands} == {"ultratech", "acc"}

    shops = observed_rollup(scene="dealer_shop_exterior", db=record_tables)
    assert shops.images == 2
    assert {count.key for count in shops.brands} == {"shyam_steel", "ultratech"}


def test_the_monthly_buckets(scene_records, record_tables):
    put(scene_records, "i1", ["SHYAM STEEL"], own=True, created="2026-07-15 09:00:00")
    put(scene_records, "i2", ["UltraTech"], created="2026-08-02 09:00:00")
    put(scene_records, "i3", ["TOPCEM"], created="2026-08-03 09:00:00")

    rollup = observed_rollup(db=record_tables)
    assert [bucket["month"] for bucket in rollup.by_month] == ["2026-07", "2026-08"]
    assert rollup.by_month[0]["own"] == 1
    assert rollup.by_month[1]["competitor"] == 1
    assert rollup.by_month[1]["unmatched"] == 1


def test_the_group_by_collapses_answers_not_rows(scene_records, record_tables):
    """Twelve images giving one answer is one group, and the catalogue runs once."""
    for n in range(12):
        put(scene_records, f"i{n}", ["SHYAM STEEL"], own=True)
    rollup = observed_rollup(db=record_tables)
    assert rollup.images == 12
    assert rollup.groups_read == 1
    assert rollup.brands[0].images == 12


def test_a_capped_read_says_it_was_capped(scene_records, record_tables):
    """A short total that reads like a complete one is the failure worth a flag."""
    for n in range(6):
        put(scene_records, f"i{n}", [f"BRAND {n}"])
    rollup = observed_rollup(max_groups=3, db=record_tables)
    assert rollup.truncated is True
    assert rollup.groups_read == 3
    assert "totals are short" in rollup.message


def test_an_empty_corpus_answers_rather_than_dividing_by_zero(scene_records, record_tables):
    rollup = observed_rollup(db=record_tables)
    assert rollup.images == 0
    assert rollup.brands == []
    assert "No scene record" in rollup.message


# --- one account: declared against observed -----------------------------------


class FakeVisitDb:
    def __init__(self, visits, profile=None):
        self._visits = visits
        self._profile = profile

    def site_visits(self, dealer_id, date_from=None, date_to=None, limit=0):
        return list(self._visits)

    def dealer_profiles(self, dealer_ids):
        wanted = list(dealer_ids)
        if self._profile is None or not wanted:
            return {}
        return {wanted[0]: self._profile}


class FakeUrlStore:
    def __init__(self, mapping):
        self._mapping = dict(mapping)

    def image_ids_for_urls(self, urls):
        return {url: self._mapping[url] for url in urls if url in self._mapping}


class FakeSceneStore:
    def __init__(self, records):
        self._records = dict(records)

    def get_many(self, image_ids):
        return {i: self._records[i] for i in image_ids if i in self._records}


def _visit(url, day="2026-08-01"):
    return VisitDetail(
        source_url=url, visit_date=day, entry_timestamp=f"{day} 09:00:00",
        latitude=22.5726, longitude=88.3639, dealer_id="D1", selfie_status=1,
    )


def _record(brands):
    return {"brands_visible": join_list(list(brands))}


def _dealer(declared, observed_brands, name="A Dealer", title="Dealer"):
    profile = DealerProfile(
        dealer_id="D1", dealer_name=name, account_title=title, other_brand=declared
    )
    visits = [_visit(f"u{n}") for n in range(len(observed_brands))]
    ids = {f"u{n}": f"i{n}" for n in range(len(observed_brands))}
    records = {f"i{n}": _record(brands) for n, brands in enumerate(observed_brands)}
    return dealer_brands(
        "D1",
        visit_db=FakeVisitDb(visits, profile),
        url_store=FakeUrlStore(ids),
        scene_store=FakeSceneStore(records),
    )


def test_declared_and_observed_agreeing():
    report = _dealer("TATA", [["TATA TISCON"], ["Tata"]])
    assert report.declared_text == "TATA"
    assert [row["display"] for row in report.declared] == ["Tata Tiscon"]
    assert [(c.key, c.images) for c in report.observed] == [("tata", 2)]
    assert report.agreed == ["Tata Tiscon"]
    assert report.declared_not_seen == []
    assert report.seen_not_declared == []


def test_a_declared_sentence_is_split_into_its_brands():
    """`tata then shyam` appears on 234 real accounts: two brands and an order."""
    report = _dealer("tata then shyam", [["SHYAM STEEL"]])
    assert {row["key"] for row in report.declared} == {"tata", "shyam_steel"}
    assert report.agreed == ["Shyam Steel"]
    assert report.declared_not_seen == ["Tata Tiscon"]


@pytest.mark.parametrize(
    "declared,keys",
    [
        ("TATA TISCON SD", {"tata"}),
        ("Shyam steel / Tata", {"shyam_steel", "tata"}),
        ("jindal then shyam", {"jindal", "shyam_steel"}),
        ("BALMUKUND THEN SHYAM", {"balmukund", "shyam_steel"}),
        ("Local to shyam", {"shyam_steel"}),
    ],
)
def test_the_real_spellings_of_the_declared_field(declared, keys):
    report = _dealer(declared, [])
    assert {row["key"] for row in report.declared} == keys


def test_a_declared_fragment_that_resolves_to_nothing_is_kept_intact():
    """`Durgapur` is on 471 accounts and is either a brand or a steel town.

    Only a person can say which, so it comes back verbatim rather than dropped.
    """
    report = _dealer("new site", [])
    assert report.declared == []
    assert report.declared_unmatched == ["new site"]


def test_seen_but_not_declared():
    report = _dealer(None, [["SHYAM STEEL"], ["UltraTech"]])
    assert report.declared_text is None
    assert report.declared == []
    assert set(report.seen_not_declared) == {"Shyam Steel", "UltraTech"}
    assert report.agreed == []
    assert "seen but not declared" in report.message


def test_an_incidental_brand_never_reaches_the_comparison():
    """A `motorola` watermark is not a brand this account carries or fails to."""
    report = _dealer("TATA", [["motorola", "TATA"]])
    assert ("motorola", 1) in [(c.key, c.images) for c in report.observed]
    assert report.agreed == ["Tata Tiscon"]
    assert report.seen_not_declared == []
    assert report.declared_not_seen == []


def test_an_account_with_no_ingested_photographs_says_that():
    profile = DealerProfile(dealer_id="D1", dealer_name="A Dealer", other_brand="TATA")
    report = dealer_brands(
        "D1",
        visit_db=FakeVisitDb([_visit("u1")], profile),
        url_store=FakeUrlStore({}),
        scene_store=FakeSceneStore({}),
    )
    assert report.visits_read == 1
    assert report.images == 0
    assert "none of whose photographs have been ingested" in report.message


def test_an_account_with_no_visits_says_that_instead():
    report = dealer_brands(
        "D1",
        visit_db=FakeVisitDb([], None),
        url_store=FakeUrlStore({}),
        scene_store=FakeSceneStore({}),
    )
    assert report.visits_read == 0
    assert "No visit is logged" in report.message


def test_an_empty_dealer_number_is_refused():
    with pytest.raises(ValueError):
        dealer_brands("  ", visit_db=FakeVisitDb([]))
