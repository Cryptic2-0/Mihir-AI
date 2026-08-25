"""The brand catalogue: four spellings of one brand becoming one brand.

The spellings tested here are the real ones. `SHYAM STEEL` (76 rows),
`Shyam Steel` (18), `SHYAM` (3), `TATA TISCON` (7), `TATA` (5), `BIRLA HIL` (5),
`TMT` alone (3) and `motorola` (31) were all read off images in this corpus;
`tata then shyam` (234 rows) and `SSIL` (92) come from
`dealer_master.other_brand`. Nothing below is a hypothetical.
"""
import pytest

from app.core.brand_catalog import (
    BRANDS,
    CATEGORIES,
    GENERIC,
    SOURCES,
    brand_by_key,
    categorise,
    match_one,
    match_values,
    normalise,
    source_mix,
)


# --- the catalogue itself ------------------------------------------------------


def test_every_entry_is_well_formed():
    keys = set()
    for brand in BRANDS:
        assert brand.key not in keys, f"duplicate key {brand.key}"
        keys.add(brand.key)
        assert brand.category in CATEGORIES, f"{brand.key}: {brand.category}"
        assert brand.source in SOURCES, f"{brand.key}: {brand.source}"
        assert brand.display.strip()
        # An entry with neither is unmatchable, which is worse than absent.
        assert brand.phrases or brand.tokens, f"{brand.key} can never match"


def test_aliases_are_stored_normalised():
    """A phrase or token that does not survive `normalise` can never match.

    `match_one` normalises the *input* and then compares against these, so an
    alias written `Tata-Tiscon` or `UltraTech` would be dead weight.
    """
    for brand in BRANDS:
        for phrase in brand.phrases:
            assert phrase == normalise(phrase), f"{brand.key}: {phrase!r}"
        for token in brand.tokens:
            assert token == normalise(token), f"{brand.key}: {token!r}"
            assert " " not in token, f"{brand.key}: {token!r} is a phrase, not a token"


def test_no_token_is_a_generic_word():
    """`steel` as a token would make every steel brand match every other."""
    for brand in BRANDS:
        for token in brand.tokens:
            assert token not in GENERIC, f"{brand.key} claims the generic word {token!r}"


def test_no_two_brands_claim_the_same_token():
    """A shared token makes the match depend on dictionary order."""
    seen = {}
    for brand in BRANDS:
        for token in brand.tokens:
            assert token not in seen, f"{token!r} claimed by {seen.get(token)} and {brand.key}"
            seen[token] = brand.key


def test_exactly_one_brand_is_ours():
    own = [brand for brand in BRANDS if brand.own]
    assert [brand.key for brand in own] == ["shyam_steel"]


def test_source_mix_covers_every_source():
    mix = source_mix()
    assert set(mix) == set(SOURCES)
    assert sum(mix.values()) == len(BRANDS)
    # Most of the catalogue must be evidence rather than trade knowledge, or the
    # provenance labelling is not buying anything.
    assert mix["corpus"] + mix["declared"] > mix["trade"]


def test_incidental_is_not_a_competitor():
    """A handset watermark is not a rival steel brand."""
    motorola = brand_by_key("motorola")
    assert motorola.category == "incidental"
    assert motorola.competitor is False
    assert motorola.own is False


# --- normalisation ------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("SHYAM STEEL", "shyam steel"),
        ("TATA-TISCON", "tata tiscon"),
        ("jk.cement", "jk cement"),
        ("  Ambuja   Cement  ", "ambuja cement"),
        ("Kay2", "kay2"),
        ("", ""),
        (None, ""),
    ],
)
def test_normalise(raw, expected):
    assert normalise(raw) == expected


# --- matching -----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,key",
    [
        # The four real spellings of one brand.
        ("SHYAM STEEL", "shyam_steel"),
        ("Shyam Steel", "shyam_steel"),
        ("SHYAM", "shyam_steel"),
        ("Shyam steel tmt 500d", "shyam_steel"),
        ("SSIL", "shyam_steel"),
        ("SSML", "shyam_steel"),
        # And of another.
        ("TATA TISCON", "tata"),
        ("TATA", "tata"),
        ("Tata tiscon", "tata"),
        ("TATA TISCON SD", "tata"),
        ("TATA TISCON TMT ", "tata"),
        ("Tata Steel", "tata"),
        # Read off images in this corpus.
        ("UltraTech", "ultratech"),
        ("ACC", "acc"),
        ("Ambuja Cement", "ambuja"),
        ("JINDAL PANTHER", "jindal"),
        ("BANGUR", "bangur"),
        ("RAMCO", "ramco"),
        ("STAR CEMENT", "star_cement"),
        ("Dalmia", "dalmia"),
        ("motorola", "motorola"),
        ("REDMI", "xiaomi"),
        ("Galaxy", "samsung"),
        ("Safari", "skybags"),
    ],
)
def test_match_one_resolves_real_transcriptions(raw, key):
    brand = match_one(raw)
    assert brand is not None, f"{raw!r} matched nothing"
    assert brand.key == key


def test_shyam_century_is_not_shyam_steel():
    """The whole reason phrases are matched before tokens.

    Shyam Century Ferrous is a different company and the questionnaire's own
    competitor list names it. Matching on the token `shyam` would file a rival
    as own-brand, which is the one error in this file that would be invisible in
    a report and change its conclusion.
    """
    assert match_one("Shyam Century").key == "shyam_century"
    assert match_one("SHYAM CENTURY TMT").key == "shyam_century"
    assert match_one("Shyam Century").own is False
    # And the plain one is unaffected.
    assert match_one("Shyam Steel").own is True


def test_birla_hil_is_birla_and_hil_alone_is_hil():
    """Two brands, one of which contains the other's whole name."""
    assert match_one("BIRLA HIL").key == "birla"
    assert match_one("HIL").key == "hil"
    assert match_one("Birla").key == "birla"


@pytest.mark.parametrize("raw", ["TMT", "steel", "CEMENT", "Local", "Local tmt", "YES", "No", "500D"])
def test_generic_words_are_not_brands(raw):
    """`TMT` alone was read three times off boards whose name was illegible.

    Counted as a brand it would be in the top five. It is a process.
    """
    assert match_one(raw) is None


@pytest.mark.parametrize("raw", ["AWESOME", "MATRIX", "TOPCEM", "PRIMARY STEEL", "", None, "   "])
def test_unknown_names_match_nothing(raw):
    """The tail is reported, not guessed at. None is the honest answer."""
    assert match_one(raw) is None


def test_a_generic_word_beside_a_brand_does_not_block_it():
    assert match_one("STEEL TATA").key == "tata"
    assert match_one("Ambuja cement ltd").key == "ambuja"


# --- several at once ----------------------------------------------------------


def test_match_values_deduplicates_one_brand_seen_twice():
    """`SHYAM STEEL` and `Shyam` on one board is one brand, not two."""
    brands, leftover = match_values(["SHYAM STEEL", "Shyam", "SSIL"])
    assert [brand.key for brand in brands] == ["shyam_steel"]
    assert leftover == []


def test_match_values_keeps_the_tail_intact():
    brands, leftover = match_values(["SHYAM STEEL", "TOPCEM", "TMT", "TOPCEM"])
    assert [brand.key for brand in brands] == ["shyam_steel"]
    # Deduplicated, in first-seen order, and verbatim -- this is the work list
    # for extending the catalogue, so the spelling matters.
    assert leftover == ["TOPCEM", "TMT"]


def test_match_values_returns_catalogue_order_not_input_order():
    """Two runs on the same board must render the same list."""
    forward, _ = match_values(["UltraTech", "TATA", "SHYAM STEEL"])
    backward, _ = match_values(["SHYAM STEEL", "TATA", "UltraTech"])
    assert [brand.key for brand in forward] == [brand.key for brand in backward]


def test_match_values_ignores_blanks():
    brands, leftover = match_values(["", None, "   ", "TATA"])
    assert [brand.key for brand in brands] == ["tata"]
    assert leftover == []


def test_categorise_reports_every_category_including_the_empty_ones():
    """A zero is the interesting number when the question is "any competitor?"."""
    brands, _ = match_values(["SHYAM STEEL", "UltraTech", "motorola"])
    counts = categorise(brands)
    assert set(counts) == set(CATEGORIES)
    assert counts["own"] == 1
    assert counts["cement"] == 1
    assert counts["incidental"] == 1
    assert counts["steel"] == 0
