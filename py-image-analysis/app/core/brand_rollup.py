"""Counting brands across the corpus, and against what the account declared.

`app/core/brand_catalog.py` decides what one transcription names. This is the
aggregate over it: how many images carry each brand, what share of them is ours,
and -- the comparison neither source can make alone -- whether the brand a field
user recorded the account as carrying is the brand the photographs show.

**Read entirely from `image_scenes`.** Every answer was paid for once at
ingestion. Nothing here embeds, probes or fetches an image, so a rollup can be
re-run after every change to the catalogue for the cost of one local query.

**Aggregated in SQL, matched in Python, and the split is deliberate.**
`brands_visible` is a semicolon-joined free-text cell, and splitting it in SQL
would put the catalogue's matching rules -- which are Python, and are tested as
Python -- into a `regexp_split_to_table` nobody can read. What SQL can do is
collapse the rows: the distinct combinations of (month, brands cell, own flag,
competitor
flag) number in the low thousands where the rows number in the tens of
thousands, and one `GROUP BY` turns the read from "every row in the corpus" into
"every distinct answer, with its count". The catalogue then runs once per
distinct answer rather than once per image.

**The questionnaire's two brand booleans are used as a check, not as data.**
`own_brand_visible` asks specifically whether Shyam Steel appears anywhere in
the image, and it can be true when `brands_visible` names nothing -- a logo on a
shutter with no legible wordmark is exactly that case. So the two are counted
separately and their disagreement is reported:

    own_flag_without_name   the flag says ours, the transcription did not read it
    name_without_own_flag   the transcription read ours, the flag says no

Neither is an error to be corrected. They are two different questions about one
photograph, and a rollup that silently preferred one of them would be hiding the
only evidence of how often the reading is uncertain.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.brand_catalog import (
    BRANDS,
    CATEGORIES,
    Brand,
    match_one,
    source_mix,
)
from app.core.scene_record import TABLE as SCENE_TABLE, split_list

logger = logging.getLogger(__name__)

__all__ = [
    "BrandCount",
    "BrandRollup",
    "DealerBrands",
    "dealer_brands",
    "observed_rollup",
]

# Casting the TIMESTAMP to text and taking the first seven characters is
# `YYYY-MM`. `to_char(created_at, 'YYYY-MM')` says the same thing more plainly
# now that PostgreSQL is the only dialect -- this spelling is left alone because
# it is what produced every month key already in use, and a rollup whose keys
# changed shape would silently stop lining up with a saved one.
_MONTH = "SUBSTR(CAST(created_at AS TEXT), 1, 7)"

# The separators people actually used in `dealer_master.other_brand`: commas,
# slashes, ampersands, and the words `then`, `and`, `to`. `tata then shyam`
# appears 234 times and is two brands with an order of preference in between.
_DECLARED_SPLIT = re.compile(r"[,/&+]|\bthen\b|\band\b|\bto\b", re.IGNORECASE)

# How many unmatched transcriptions to name in the answer. The tail is long and
# the point of showing it is auditability -- enough examples to tell a missing
# brand from a genuine one-off, not the whole list.
UNMATCHED_EXAMPLES = 25


@dataclass
class BrandCount:
    """One brand, and how many images carried it."""

    key: str
    display: str
    category: str
    source: str
    images: int = 0

    def to_dict(self, total: int) -> Dict[str, Any]:
        return {
            "key": self.key,
            "display": self.display,
            "category": self.category,
            "source": self.source,
            "images": self.images,
            # Share of every image read, not of the images that carried a brand.
            # The other denominator makes a brand look several times commoner
            # than it is, because two thirds of this corpus has no legible
            # signboard at all.
            "share": round(self.images / total, 6) if total else 0.0,
        }


@dataclass
class BrandRollup:
    """Brand counts over a window of the corpus."""

    images: int = 0
    images_with_brand: int = 0
    images_with_text: int = 0
    brands: List[BrandCount] = field(default_factory=list)
    categories: Dict[str, int] = field(default_factory=dict)
    unmatched_images: int = 0
    unmatched: List[Dict[str, Any]] = field(default_factory=list)
    own_flag_images: int = 0
    competitor_flag_images: int = 0
    own_flag_without_name: int = 0
    name_without_own_flag: int = 0
    by_month: List[Dict[str, Any]] = field(default_factory=list)
    groups_read: int = 0
    truncated: bool = False
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    scene: Optional[str] = None
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "images": self.images,
            "images_with_brand": self.images_with_brand,
            "images_with_text": self.images_with_text,
            "brands": [count.to_dict(self.images) for count in self.brands],
            "categories": dict(self.categories),
            "unmatched_images": self.unmatched_images,
            "unmatched": list(self.unmatched),
            "own_flag_images": self.own_flag_images,
            "competitor_flag_images": self.competitor_flag_images,
            "own_flag_without_name": self.own_flag_without_name,
            "name_without_own_flag": self.name_without_own_flag,
            "by_month": list(self.by_month),
            "catalogue_sources": source_mix(),
            "groups_read": self.groups_read,
            "truncated": self.truncated,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "scene": self.scene,
            "message": self.message,
        }


def _as_bool(value: Any) -> Optional[bool]:
    """A stored flag as a bool. None is "the model was never asked"."""
    if isinstance(value, bool) or value is None:
        return value
    word = str(value).strip().lower()
    if not word:
        return None
    return word in ("true", "1", "yes")


def _as_int(value: Any) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _where(
    date_from: Optional[str],
    date_to: Optional[str],
    scene: Optional[str],
) -> Tuple[str, List[Any]]:
    """The filter, pushed into SQL rather than applied after the read.

    `created_at` is compared as text, which works because the column is written
    as `YYYY-MM-DD HH:MM:SS` by `scene_record._as_timestamp` and read back the
    same way on both backends -- so a lexical comparison is a chronological one.
    `date_to` is inclusive of the whole day: the bound is the day plus one
    character, so `2026-08-31` includes `2026-08-31 23:59:59`.
    """
    clauses: List[str] = []
    params: List[Any] = []
    if date_from:
        clauses.append("CAST(created_at AS TEXT) >= %s")
        params.append(f"{str(date_from).strip()[:10]} 00:00:00")
    if date_to:
        clauses.append("CAST(created_at AS TEXT) <= %s")
        params.append(f"{str(date_to).strip()[:10]} 23:59:59")
    if scene:
        clauses.append("LOWER(scene) = %s")
        params.append(str(scene).strip().lower())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where, params


def observed_rollup(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    scene: Optional[str] = None,
    max_groups: Optional[int] = None,
    db=None,
) -> BrandRollup:
    """Every brand the corpus has read, over a window.

    One query. The rows it returns are distinct *answers* rather than images:
    each carries a count, and the catalogue is applied to the answer once
    however many images gave it.

    `max_groups` bounds the read. When it bites, the answer is short by the
    groups that were dropped and `truncated` says so -- a silently capped total
    that reads like a complete one is the one failure mode worth a flag of its
    own here.
    """
    from app.config import get_settings

    if db is None:
        from app.core.record_db import get_record_db

        db = get_record_db()
    cap = int(
        max_groups if max_groups is not None
        else getattr(get_settings(), "brand_rollup_max_groups", 20000)
    )

    rollup = BrandRollup(date_from=date_from, date_to=date_to, scene=scene)
    where, params = _where(date_from, date_to, scene)
    sql = (
        f"SELECT {_MONTH} AS month, brands_visible, own_brand_visible, "
        f"competitor_brand_visible, text_present, COUNT(*) AS images "
        f"FROM {SCENE_TABLE} {where} "
        f"GROUP BY {_MONTH}, brands_visible, own_brand_visible, "
        f"competitor_brand_visible, text_present "
        f"ORDER BY COUNT(*) DESC"
    )
    if cap > 0:
        sql += " LIMIT %s"
        params = [*params, cap + 1]

    rows = db.select(sql, params)
    if cap > 0 and len(rows) > cap:
        rollup.truncated = True
        rows = rows[:cap]
    rollup.groups_read = len(rows)

    per_brand: Dict[str, int] = defaultdict(int)
    per_category: Dict[str, int] = {name: 0 for name in CATEGORIES}
    per_unmatched: Dict[str, int] = defaultdict(int)
    months: Dict[str, Dict[str, Any]] = {}

    for row in rows:
        images = _as_int(row.get("images"))
        if images <= 0:
            continue
        month = (row.get("month") or "")[:7] or "unknown"
        own_flag = _as_bool(row.get("own_brand_visible")) is True
        competitor_flag = _as_bool(row.get("competitor_brand_visible")) is True
        has_text = _as_bool(row.get("text_present")) is True

        # `comma_ok` is off: this cell was written by `scene_record.join_list`
        # with "; ", and the tolerance exists for the vector metadata, which is
        # not what is being read here. Guessing the separator is what once split
        # `SISCON TMT, Ltd` down the comma in a company name.
        values = split_list(row.get("brands_visible"))
        brands: Dict[str, Brand] = {}
        leftover: List[str] = []
        for value in values:
            brand = match_one(value)
            if brand is None:
                if value not in leftover:
                    leftover.append(value)
                continue
            brands.setdefault(brand.key, brand)

        rollup.images += images
        if has_text:
            rollup.images_with_text += images
        if brands:
            rollup.images_with_brand += images
        if own_flag:
            rollup.own_flag_images += images
        if competitor_flag:
            rollup.competitor_flag_images += images

        named_own = any(brand.own for brand in brands.values())
        if own_flag and not named_own:
            rollup.own_flag_without_name += images
        if named_own and not own_flag:
            rollup.name_without_own_flag += images

        for key, brand in brands.items():
            per_brand[key] += images
            per_category[brand.category] += images
        if leftover:
            rollup.unmatched_images += images
            for value in leftover:
                per_unmatched[value] += images

        bucket = months.setdefault(
            month,
            {"month": month, "images": 0, "images_with_brand": 0,
             "own": 0, "competitor": 0, "unmatched": 0},
        )
        bucket["images"] += images
        if brands:
            bucket["images_with_brand"] += images
        if named_own:
            bucket["own"] += images
        if any(brand.competitor for brand in brands.values()):
            bucket["competitor"] += images
        if leftover:
            bucket["unmatched"] += images

    # Catalogue order inside a count tie, so two runs on the same data render
    # the same list.
    order = {brand.key: position for position, brand in enumerate(BRANDS)}
    rollup.brands = sorted(
        (
            BrandCount(
                key=brand.key,
                display=brand.display,
                category=brand.category,
                source=brand.source,
                images=per_brand[brand.key],
            )
            for brand in BRANDS
            if per_brand.get(brand.key)
        ),
        key=lambda count: (-count.images, order[count.key]),
    )
    rollup.categories = per_category
    rollup.unmatched = [
        {"text": text, "images": images}
        for text, images in sorted(
            per_unmatched.items(), key=lambda kv: (-kv[1], kv[0])
        )[:UNMATCHED_EXAMPLES]
    ]
    rollup.by_month = [months[month] for month in sorted(months)]
    rollup.message = _rollup_message(rollup)
    return rollup


def _rollup_message(rollup: BrandRollup) -> str:
    if not rollup.images:
        return "No scene record falls in this window."
    own = next((count for count in rollup.brands if count.key == "shyam_steel"), None)
    parts = [
        f"{rollup.images} image(s) read, {rollup.images_with_brand} carrying a brand "
        f"this catalogue recognises"
    ]
    if own:
        parts.append(f"Shyam Steel on {own.images}")
    if rollup.unmatched_images:
        parts.append(f"{rollup.unmatched_images} carrying a name it could not place")
    if rollup.truncated:
        parts.append("the group read was capped, so these totals are short")
    return "; ".join(parts) + "."


# --- one account: declared against observed ------------------------------------


@dataclass
class DealerBrands:
    """What one account says it carries, beside what its photographs show."""

    dealer_id: str
    declared_text: Optional[str] = None
    declared: List[Dict[str, Any]] = field(default_factory=list)
    declared_unmatched: List[str] = field(default_factory=list)
    observed: List[BrandCount] = field(default_factory=list)
    images: int = 0
    images_with_brand: int = 0
    visits_read: int = 0
    agreed: List[str] = field(default_factory=list)
    declared_not_seen: List[str] = field(default_factory=list)
    seen_not_declared: List[str] = field(default_factory=list)
    account_title: Optional[str] = None
    dealer_name: Optional[str] = None
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dealer_id": self.dealer_id,
            "dealer_name": self.dealer_name,
            "account_title": self.account_title,
            "declared_text": self.declared_text,
            "declared": list(self.declared),
            "declared_unmatched": list(self.declared_unmatched),
            "observed": [count.to_dict(self.images) for count in self.observed],
            "images": self.images,
            "images_with_brand": self.images_with_brand,
            "visits_read": self.visits_read,
            "agreed": list(self.agreed),
            "declared_not_seen": list(self.declared_not_seen),
            "seen_not_declared": list(self.seen_not_declared),
            "message": self.message,
        }


def _declared_brands(text: Optional[str]) -> Tuple[List[Brand], List[str]]:
    """`dealer_master.other_brand` as brands, and what would not resolve.

    The column is free text a field user typed and it holds sentences as often
    as names: `tata then shyam` (234 rows) is two brands and an order of
    preference, `Local to shyam` is one brand and a story, and `new site` is
    neither. So it is split on the separators people actually used -- commas,
    slashes, `&`, and the words `then` and `and` -- and each fragment is matched
    on its own. A fragment that matches nothing is returned intact rather than
    dropped, because `Durgapur` appearing 471 times is either a brand this
    catalogue is missing or a steel town, and only a person can say which.
    """
    if not text:
        return [], []
    fragments = [part.strip() for part in _DECLARED_SPLIT.split(str(text)) if part.strip()]
    matched: Dict[str, Brand] = {}
    leftover: List[str] = []
    for fragment in fragments:
        brand = match_one(fragment)
        if brand is None:
            if fragment not in leftover:
                leftover.append(fragment)
            continue
        matched.setdefault(brand.key, brand)
    return [brand for brand in BRANDS if brand.key in matched], leftover


def dealer_brands(
    dealer_id: str,
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    visit_db=None,
    url_store=None,
    scene_store=None,
) -> DealerBrands:
    """One account's declared brands against the ones read off its photographs.

    Three reads: the account's visits (indexed on `dealer_id`), the account's
    master row (primary key), and the local scene records for whichever of its
    links have been ingested. Nothing is embedded.

    The three lists at the end are the answer:

      `agreed`             declared and photographed
      `declared_not_seen`  the account says it carries this; no image shows it
      `seen_not_declared`  an image shows it; the account never said so

    None of the three is a finding on its own. A dealer whose board carries a
    competitor's hoarding is normal in this trade, and `other_brand` is one
    field a field user filled in once. What they are is a list of the accounts
    worth asking about, ordered by nothing -- the ordering is the reviewer's.
    """
    number = str(dealer_id or "").strip()
    if not number:
        raise ValueError("Supply a dealer number")

    if visit_db is None:
        from app.core.visit_db import get_visit_db

        visit_db = get_visit_db()
    if url_store is None:
        from app.core.url_record import get_url_record_store

        url_store = get_url_record_store()
    if scene_store is None:
        from app.core.scene_record import get_scene_record_store

        scene_store = get_scene_record_store()

    report = DealerBrands(dealer_id=number)

    profiles = visit_db.dealer_profiles([number])
    profile = profiles.get(number)
    if profile is not None:
        report.declared_text = profile.other_brand
        report.dealer_name = profile.dealer_name
        report.account_title = profile.account_title

    declared, declared_leftover = _declared_brands(report.declared_text)
    report.declared = [
        {"key": brand.key, "display": brand.display, "category": brand.category}
        for brand in declared
    ]
    report.declared_unmatched = declared_leftover

    visits = visit_db.site_visits(number, date_from=date_from, date_to=date_to)
    report.visits_read = len(visits)
    links = sorted({(v.source_url or "").strip() for v in visits if (v.source_url or "").strip()})
    image_ids = url_store.image_ids_for_urls(links) if links else {}
    scenes = scene_store.get_many(set(image_ids.values())) if image_ids else {}

    per_brand: Dict[str, int] = defaultdict(int)
    for record in scenes.values():
        report.images += 1
        values = split_list(record.get("brands_visible"))
        found: Dict[str, Brand] = {}
        for value in values:
            brand = match_one(value)
            if brand is not None:
                found.setdefault(brand.key, brand)
        if found:
            report.images_with_brand += 1
        for key in found:
            per_brand[key] += 1

    order = {brand.key: position for position, brand in enumerate(BRANDS)}
    report.observed = sorted(
        (
            BrandCount(
                key=brand.key,
                display=brand.display,
                category=brand.category,
                source=brand.source,
                images=per_brand[brand.key],
            )
            for brand in BRANDS
            if per_brand.get(brand.key)
        ),
        key=lambda count: (-count.images, order[count.key]),
    )

    declared_keys = {brand.key for brand in declared}
    seen_keys = {count.key for count in report.observed}
    # `incidental` never appears in any of the three: a handset watermark is not
    # a brand this account carries or fails to carry.
    trade = {
        brand.key for brand in BRANDS if brand.category != "incidental"
    }
    report.agreed = _display(declared_keys & seen_keys & trade)
    report.declared_not_seen = _display((declared_keys - seen_keys) & trade)
    report.seen_not_declared = _display((seen_keys - declared_keys) & trade)
    report.message = _dealer_message(report)
    return report


def _display(keys: Iterable[str]) -> List[str]:
    """Brand keys as display names, in catalogue order."""
    wanted = set(keys)
    return [brand.display for brand in BRANDS if brand.key in wanted]


def _dealer_message(report: DealerBrands) -> str:
    if not report.visits_read:
        return f"No visit is logged against dealer {report.dealer_id} in this window."
    if not report.images:
        return (
            f"{report.visits_read} visit(s) found, none of whose photographs have been "
            f"ingested, so there is nothing to compare the declared brand against."
        )
    parts = [f"{report.images} photograph(s) read of {report.visits_read} visit(s)"]
    if report.declared_text:
        parts.append(f"the account declares {report.declared_text!r}")
    else:
        parts.append("the account declares no other brand")
    if report.agreed:
        parts.append(f"agreeing on {', '.join(report.agreed)}")
    if report.seen_not_declared:
        parts.append(f"{', '.join(report.seen_not_declared)} seen but not declared")
    return "; ".join(parts) + "."
