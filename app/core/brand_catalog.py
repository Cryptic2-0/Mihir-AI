"""Turning what was *read off a signboard* into a brand that can be counted.

`brands_visible` is the one list field in the questionnaire with no closed set of
values: the prompt asks the model to transcribe company names verbatim and never
to write one it cannot literally read. That is the right instruction -- a closed
enum would have the model choosing the nearest listed brand for a board it could
only half see -- and it means the column holds free text. Measured on the 2,009
rows the corpus holds today, one steel brand arrives spelled at least four ways:

    SHYAM STEEL (76)   Shyam Steel (18)   SHYAM (3)   Shyam steel tmt
    TATA TISCON (7)    TATA (5)           Tata tiscon        TATA TISCON SD

Counted raw, those are eight brands. This module is what makes them two.

**Three things in the column are not trade brands at all**, and the counts have
to say so rather than quietly fold them in:

  * Handset and consumer names -- `motorola` (31 rows), `REDMI`, `Galaxy`,
    `Skybags`, `Safari`. These are watermarks and objects in the frame, not
    steel. They get their own `incidental` bucket, because dropping them
    silently would make the unmatched tail look smaller than it is.
  * Generic words -- `TMT` on its own, read off a board whose brand was
    unreadable. `TMT` is a process, not a company.
  * Everything else. `unmatched` is reported as a first-class category with its
    own examples, because the honest headline for this data is "31% Shyam Steel,
    5% we could not place", not a share-of-voice figure computed as though the
    tail did not exist.

**`shyam century` is not Shyam Steel.** Shyam Century Ferrous is a different
company, and the questionnaire's own competitor list names it. Matching on the
token `shyam` alone would file it as own-brand, which is why phrases are matched
before tokens and the longest phrase wins -- see `match_one`.

**Every entry carries where it came from**, in `source`, because a catalogue is
the kind of file that grows by guesswork otherwise:

    corpus         read off an image already in `image_scenes.brands_visible`
    declared       written by a field user into `dealer_master.other_brand`
    questionnaire  named in the `competitor_brand_visible` note in
                   app/core/image_fields.py
    trade          a brand of this trade that this corpus has not yet shown.
                   Added so a first sighting lands in a named bucket instead of
                   the unmatched tail -- and flagged, so nobody reads a row of
                   zeroes as a market finding.

`GET /brands/catalog` reports the count by source, so "how much of this file is
evidence" is a question with an answer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

__all__ = [
    "BRANDS",
    "Brand",
    "CATEGORIES",
    "GENERIC",
    "SOURCES",
    "brand_by_key",
    "categorise",
    "match_one",
    "match_values",
    "normalise",
    "source_mix",
]

# What a brand is *for*, from this business's point of view. `own` is the one
# category with a single member, and it exists as a category rather than a flag
# because a report's headline is the own-versus-competitor split.
CATEGORIES: Tuple[str, ...] = ("own", "steel", "cement", "building", "incidental")

# Where the catalogue got each entry. See the module docstring.
SOURCES: Tuple[str, ...] = ("corpus", "declared", "questionnaire", "trade")


@dataclass(frozen=True)
class Brand:
    """One canonical brand, and every way this corpus spells it.

    `phrases` are matched first and longest-first, as whole words inside the
    normalised value. They are what keeps `shyam century` off `shyam steel` and
    `jindal panther` on Jindal rather than on a hypothetical Panther.

    `tokens` are single distinctive words, matched only after every phrase in
    the whole catalogue has failed. A token has to be a word that means this
    brand and nothing else in this corpus: `tata` qualifies, `steel` does not.
    """

    key: str
    display: str
    category: str
    source: str
    phrases: Tuple[str, ...] = field(default_factory=tuple)
    tokens: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def own(self) -> bool:
        return self.category == "own"

    @property
    def competitor(self) -> bool:
        """A trade brand that is not ours. `incidental` is not a competitor."""
        return self.category in ("steel", "cement", "building")

    @property
    def evidenced(self) -> bool:
        """Whether anything in either database has actually shown this brand."""
        return self.source in ("corpus", "declared")


BRANDS: Tuple[Brand, ...] = (
    # --- ours ----------------------------------------------------------------
    # `ssil` and `ssml` are how field users write it in
    # `dealer_master.other_brand` -- 92 and 87 rows. They are not guesses.
    Brand(
        "shyam_steel", "Shyam Steel", "own", "corpus",
        phrases=("shyam steel", "shyam tmt", "shyam sariya"),
        tokens=("shyam", "ssil", "ssml"),
    ),

    # --- steel ---------------------------------------------------------------
    # Shyam Century being written first here is not what protects it: ordering
    # inside this tuple decides nothing. `match_one` sorts every phrase in the
    # catalogue by word count, and that is what puts `shyam century` ahead of
    # the token `shyam`.
    Brand("shyam_century", "Shyam Century", "steel", "questionnaire",
          phrases=("shyam century",)),
    Brand(
        "tata", "Tata Tiscon", "steel", "corpus",
        phrases=("tata tiscon", "tata steel", "tata sariya"),
        tokens=("tata", "tiscon"),
    ),
    Brand("jsw", "JSW Neosteel", "steel", "declared",
          phrases=("jsw neosteel",), tokens=("jsw", "neosteel")),
    Brand("jindal", "Jindal Panther", "steel", "corpus",
          phrases=("jindal panther",), tokens=("jindal", "panther")),
    Brand("sail", "SAIL", "steel", "declared", phrases=("sail tmt",), tokens=("sail",)),
    Brand("kamdhenu", "Kamdhenu", "steel", "declared",
          tokens=("kamdhenu", "kamadhanu", "kamdhanu")),
    Brand("rathi", "Rathi", "steel", "declared", tokens=("rathi",)),
    Brand("captain", "Captain TMT", "steel", "declared",
          phrases=("captain tmt",), tokens=("captain",)),
    Brand("balmukund", "Balmukund", "steel", "declared",
          tokens=("balmukund", "balmukhand")),
    Brand("gallant", "Gallant", "steel", "declared", tokens=("gallant", "gallent")),
    Brand("magadh", "Magadh", "steel", "declared", tokens=("magadh",)),
    Brand("super_shakti", "Super Shakti", "steel", "declared", phrases=("super shakti",)),
    Brand("mongia", "Mongia", "steel", "declared", tokens=("mongia",)),
    Brand("kay2", "Kay2", "steel", "declared", tokens=("kay2",)),
    Brand("amba", "Amba", "steel", "declared", phrases=("amba shakti",), tokens=("amba",)),
    Brand("radhe", "Radhe", "steel", "declared", tokens=("radhe",)),
    Brand("jyoti", "Jyoti", "steel", "declared", tokens=("jyoti",)),
    Brand("scan_steels", "Scan Steels", "steel", "declared", phrases=("scan steels",),
          tokens=("scan",)),
    # `SISCON TMT, Ltd` is quoted in app/core/scene_record.py as a real
    # signboard transcription this pipeline read -- the one that proved a
    # one-item list split on the comma inside a company name.
    Brand("siscon", "Siscon", "steel", "corpus", tokens=("siscon",)),
    Brand("durgapur", "Durgapur", "steel", "declared",
          phrases=("durgapur steel",), tokens=("durgapur",)),
    Brand("kds", "KDS", "steel", "declared", tokens=("kds",)),

    # --- cement --------------------------------------------------------------
    Brand("ultratech", "UltraTech", "cement", "corpus", tokens=("ultratech",),
          phrases=("ultra tech",)),
    Brand("acc", "ACC", "cement", "corpus", tokens=("acc",)),
    Brand("ambuja", "Ambuja", "cement", "corpus", tokens=("ambuja",)),
    Brand("dalmia", "Dalmia", "cement", "corpus", tokens=("dalmia",)),
    Brand("ramco", "Ramco", "cement", "corpus", tokens=("ramco",)),
    Brand("birla", "Birla", "cement", "corpus",
          phrases=("birla hil", "mp birla"), tokens=("birla",)),
    Brand("bangur", "Bangur", "cement", "corpus", tokens=("bangur",)),
    Brand("star_cement", "Star Cement", "cement", "corpus", phrases=("star cement",)),
    Brand("nuvoco", "Nuvoco", "cement", "questionnaire", tokens=("nuvoco",)),
    Brand("prism", "Prism", "cement", "questionnaire", tokens=("prism",)),
    Brand("jk", "JK Cement", "cement", "questionnaire",
          phrases=("jk cement", "jk lakshmi", "jk super")),
    Brand("shree", "Shree Cement", "cement", "trade", phrases=("shree cement",)),
    Brand("emami", "Emami Cement", "cement", "trade", phrases=("emami cement",)),
    Brand("konark", "Konark", "cement", "trade", tokens=("konark",)),

    # --- other building materials -------------------------------------------
    # A roofing or fittings brand on a shop board is a real reading and a real
    # brand; it is simply not a steel or cement competitor, and the rollup
    # should not count it as one. `HIL` is Hyderabad Industries -- roofing
    # sheets -- and `BIRLA HIL` above is the phrase that keeps the two apart.
    Brand("hil", "HIL", "building", "corpus", tokens=("hil",)),
    Brand("asian_paints", "Asian Paints", "building", "trade", phrases=("asian paints",)),
    Brand("berger", "Berger", "building", "trade", tokens=("berger",)),
    Brand("finolex", "Finolex", "building", "trade", tokens=("finolex",)),
    Brand("astral", "Astral", "building", "trade", tokens=("astral",)),

    # --- incidental ----------------------------------------------------------
    # Every one of these is a handset watermark or an object in the frame.
    # `motorola`, `REDMI`, `Galaxy`, `Skybags` and `Safari` were read off images
    # in this corpus; the rest are the commonest values of
    # `dealer_master.manufacturer`, which is the handset the CRM app is
    # installed on -- 27,247 vivo, 22,150 samsung, 19,740 Xiaomi.
    Brand("motorola", "Motorola", "incidental", "corpus", tokens=("motorola", "moto")),
    Brand("xiaomi", "Xiaomi", "incidental", "corpus", tokens=("redmi", "xiaomi", "poco")),
    Brand("samsung", "Samsung", "incidental", "corpus", tokens=("samsung", "galaxy")),
    Brand("skybags", "Skybags", "incidental", "corpus", tokens=("skybags", "safari")),
    Brand("vivo", "vivo", "incidental", "declared", tokens=("vivo",)),
    Brand("oppo", "OPPO", "incidental", "declared", tokens=("oppo",)),
    Brand("realme", "realme", "incidental", "declared", tokens=("realme",)),
    Brand("oneplus", "OnePlus", "incidental", "declared", tokens=("oneplus",)),
    Brand("apple", "Apple", "incidental", "declared", tokens=("iphone",)),
    Brand("infinix", "Infinix", "incidental", "declared", tokens=("infinix",)),
    Brand("tecno", "Tecno", "incidental", "declared", tokens=("tecno",)),
)

_BY_KEY: Dict[str, Brand] = {brand.key: brand for brand in BRANDS}

# Words that carry no brand on their own. Every one of them appears in the
# corpus attached to a brand -- `SHYAM STEEL`, `TATA TISCON TMT`, `Ambuja
# Cement` -- and `TMT` has been read *alone* off a board whose name was
# illegible, three times. Alone, it is not an answer.
GENERIC: frozenset = frozenset({
    "tmt", "steel", "steels", "cement", "cements", "iron", "sariya", "saria",
    "bar", "bars", "rod", "rods", "wire", "pipe", "pipes", "paint", "paints",
    "ltd", "limited", "pvt", "private", "co", "company", "corp", "industries",
    "industry", "group", "india", "indian", "bharat", "brand", "agency",
    "agencies", "traders", "trading", "store", "stores", "enterprise",
    "enterprises", "hardware", "suppliers", "supplier", "and", "the",
    "fe", "fe500", "fe550", "500d", "550d", "500", "550", "grade", "xtreme",
    "local", "yes", "no", "na",
})


def normalise(value: Optional[str]) -> str:
    """One transcribed string, reduced to lowercase words separated by spaces.

    Punctuation becomes a space rather than being deleted, so `TATA-TISCON` and
    `TATA TISCON` normalise the same and `jk.cement` does not become `jkcement`.
    Digits are kept: `kay2` is a brand and `500d` is a grade, and the caller
    that cares about the difference is `GENERIC`.
    """
    if not value:
        return ""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value).lower()).split())


def _phrase_index() -> List[Tuple[str, str]]:
    """Every catalogue phrase, longest first, as (phrase, brand key).

    Longest-first is the precedence rule, and the only one: `shyam century` is
    two words and beats the one-word token `shyam`, so Shyam Century Ferrous is
    never filed as own-brand. Ties break on the phrase text so the order is
    stable between processes.
    """
    phrases = [(phrase, brand.key) for brand in BRANDS for phrase in brand.phrases]
    return sorted(phrases, key=lambda pair: (-len(pair[0].split()), pair[0]))


def _token_index() -> Dict[str, str]:
    """Single distinctive words to brand key.

    A token claimed by two brands would make the match depend on dictionary
    order, so the first entry wins and a collision stays deliberate rather than
    becoming accidental. The catalogue above has none; this keeps it that way
    when one is added.
    """
    index: Dict[str, str] = {}
    for brand in BRANDS:
        for token in brand.tokens:
            index.setdefault(token, brand.key)
    return index


_PHRASES = _phrase_index()
_TOKENS = _token_index()


def brand_by_key(key: Optional[str]) -> Optional[Brand]:
    return _BY_KEY.get(str(key or "").strip().lower())


def source_mix() -> Dict[str, int]:
    """How many catalogue entries came from each source, every source present.

    The answer to "how much of this file is evidence and how much is trade
    knowledge", which is the first thing to ask of a hand-written catalogue.
    """
    counts = {name: 0 for name in SOURCES}
    for brand in BRANDS:
        if brand.source in counts:
            counts[brand.source] += 1
    return counts


def match_one(value: Optional[str]) -> Optional[Brand]:
    """The brand one transcribed string names, or None.

    Three passes, in this order, and the order is the whole correctness of it:

      1. **Phrases, longest first.** `shyam century` before `shyam`.
      2. **Whole-string equality against a token.** `SHYAM` on its own is Shyam
         Steel; `TMT` on its own is nothing.
      3. **Any token, as a whole word.** `Shyam steel tmt 500d` matches on
         `shyam`.

    None for a generic word, for a name not in the catalogue, and for an empty
    cell. The caller reports the first two as `unmatched` with the text intact,
    which is what makes the tail auditable rather than lost.
    """
    text = normalise(value)
    if not text:
        return None

    padded = f" {text} "
    for phrase, key in _PHRASES:
        if f" {phrase} " in padded:
            return _BY_KEY[key]

    words = text.split()
    if len(words) == 1:
        if words[0] in GENERIC:
            return None
        found = _TOKENS.get(words[0])
        return _BY_KEY[found] if found else None

    for word in words:
        if word in GENERIC:
            continue
        found = _TOKENS.get(word)
        if found:
            return _BY_KEY[found]
    return None


def match_values(values: Iterable[Optional[str]]) -> Tuple[List[Brand], List[str]]:
    """Several transcriptions at once, as (brands matched, text left over).

    Both sides are deduplicated, and the brands keep catalogue order so two
    calls on the same image return the same list. A value that matched a brand
    another value already matched is dropped: `SHYAM STEEL` and `Shyam` on one
    signboard is one brand seen twice, not two brands.
    """
    matched: Dict[str, Brand] = {}
    leftover: List[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        brand = match_one(text)
        if brand is None:
            if text not in leftover:
                leftover.append(text)
            continue
        matched.setdefault(brand.key, brand)
    ordered = [brand for brand in BRANDS if brand.key in matched]
    return ordered, leftover


def categorise(brands: Iterable[Brand]) -> Dict[str, int]:
    """How many of a set of brands fall in each category.

    Every category is present in the answer, including the ones with none: a
    zero is the interesting number when the question is "did any competitor
    appear on this board".
    """
    counts = {name: 0 for name in CATEGORIES}
    for brand in brands:
        if brand.category in counts:
            counts[brand.category] += 1
    return counts
