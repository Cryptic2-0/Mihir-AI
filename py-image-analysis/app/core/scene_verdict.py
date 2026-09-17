"""The half of a verdict that was already bought, read back instead of re-asked.

`app/core/verdict_model.py` declares twenty-three answers. Six of them are
judgements over more than one photograph and a model decides those. **The other
seventeen are properties of one image, and every one of them is already sitting in
`image_scenes`**, written by the fifty-five-field questionnaire at ingest and paid
for once:

    verdict field          what already answers it
    site_activity          work_activity
    workers_visible        people_count
    ppe                    ppe_observed
    quality_left / _right  image_quality, image_usable
    structural_observations steel_form, materials_present
    progress               construction_stage, on both sides, plus the two dates

Layer three used to pay a model to derive all of that a second time, per pair, up
to fifteen times per upload, from photographs it re-uploaded thirty times. Output
tokens bill at 8.3x input, so re-deriving observations was not a rounding error on
the bill -- it *was* the bill.

**The construction stage itself is not derived here any more.** The rung, what the
reading rested on, its confidence, the indicators behind it, the days at that
stage and the floor level were all fields on this row once, and all six have gone
to the screen that answers the same question properly: `app/core/site_progress.py`
consolidates a rung from every photograph of a site, with a weighted vote, a
per-image drop reason and a timeline, where this could only ever set one upload
against one reference. What stayed of it is `progress` -- and that stayed because
it is not a reading of the building but one of the four grounds for review.

**Everything here is arithmetic over stored values.** No I/O, no model, no spend.
`progress` looks like the one real judgement in the list and is not: both
photographs carry a stage and a date, `stage_model.LADDER` puts the stages in the
order the work happens, and comparing two positions on a ladder is subtraction.

**THE VERDICT IS ABOUT THE UPLOAD. The reference is not on trial.** Every
observation field here -- the quality, the activity, the workforce, the protective
equipment, the safety reading, the structure -- is read off the **upload alone**.
The reference photograph is evidence about the upload and nothing else, and it
contributes to exactly two answers: `progress`, which needs an earlier picture of
the site by definition, and the pair verdict the model reaches. A reference is
very often months old, filed by another field user, against a different visit, and
folding its blur or its bare heads into this row would put the wrong visit on
somebody's worklist -- a flag raised by a photograph nobody is being asked about.
`quality_right` is filled and stored because the column exists, but `FLAG_RULES`
reads only `quality_left`, and that asymmetry is the whole point.

**Two rules hold everywhere, and they are the reason these fields were worded
the way they were.** A field the scene row does not carry derives
`indeterminate`, never a positive finding -- absence of an answer is not an
answer. And `no_earlier_photograph` is not `no_change`: nothing to compare against
is a different state from compared-and-unchanged, and only the second is a
finding.

**`progress` is the one answer here about a place rather than a photograph, and
it is the one that needed the reference to be an earlier photograph OF THIS
SITE.** It was not asking. Two photographs both read as `structural_frame`, taken
five weeks and eight hundred kilometres apart, filed by two field users against
two different accounts, derived `no_change` -- "the site is no further on than the
earlier photographs of it" -- off a stage two unrelated houses happened to share.
That is the `not_progressing` flag, and it put a visit on a reviewer's worklist
for a coincidence. `_same_ground` is the guard: past `SITE_CLUSTER_RADIUS_M`
between the two visit fixes there is no earlier photograph of this site to
compare against, which is `no_earlier_photograph` and is not a finding. The
distance is not evidence about the pictures -- a reused photograph shows one
place from two fixes and `same_site` says so on the evidence in the frames -- it
is evidence about whether a *timeline* exists here at all.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.stage_ladder import comparable, live_name
from app.core.stage_model import is_ladder_stage, stage_label

__all__ = [
    "DERIVED_FIELDS",
    "DealerMatch",
    "area_agreement_floor",
    "derive",
    "derive_area_agreement",
    "derive_dealer_match",
    "derive_quality",
    "derive_progress",
    "mismatch_bar",
    "same_ground",
    "site_radius_m",
]


# What `derive` answers. Named here rather than inferred, so `verdict_model` can
# assert the two halves add up to the whole questionnaire and a field added to
# one and forgotten in the other is a failed import rather than a silent null.
DERIVED_FIELDS: Tuple[str, ...] = (
    "quality_left",
    "quality_right",
    "quality_note",
    "same_site",
    "scene_agreement",
    "scene_differences",
    "dealer_match",
    "dealer_match_note",
    "dealer_photos",
    "dealer_similarity",
    "dealer_scene_agreement",
    "progress",
    "progress_note",
    "area_agreement",
    "area_note",
    "structural_observations",
    "safety_compliance",
    "safety_observations",
    "site_activity",
    "workers_visible",
    "activity_note",
    "summary",
)


# --- quality --------------------------------------------------------------------
#
# The model used to be asked this as its own reading, on the argument that "sharp
# but pointed at a wall" is a photograph the local gate passes and a model should
# not. That argument survives -- and it is `image_usable` on the questionnaire,
# which asks exactly it, and which was answered while the model was looking at
# the picture rather than at a description of it.

_QUALITY_BY_SHARPNESS = {
    "sharp": "fit",
    "slightly_soft": "fit",
    "blurry": "marginal",
    "very_blurry": "unfit",
}


def derive_quality(fields: Optional[Dict[str, Any]]) -> str:
    """Whether one photograph is fit to be analysed at all.

    `image_usable` false wins over any sharpness reading: the questionnaire's own
    note is that it is false "only when there is genuinely nothing to judge",
    which is precisely what `unfit` means here. A tack-sharp photograph of the
    inside of a pocket is unfit and not marginal.
    """
    if not fields:
        return "indeterminate"
    if fields.get("image_usable") is False:
        return "unfit"
    return _QUALITY_BY_SHARPNESS.get(_text(fields.get("image_quality")), "indeterminate")


def _quality_note(reading: str, fields: Optional[Dict[str, Any]]) -> Optional[str]:
    """What is wrong with **the upload**. Null when it is fit.

    Only the upload, even though `quality_right` is filled beside it. A sentence
    complaining about the reference would read, on the Verdict screen, as a
    complaint about the visit being reviewed.
    """
    if reading == "fit":
        return None
    if reading == "indeterminate":
        return "this photograph has no stored reading to judge it by"
    if fields and fields.get("image_usable") is False:
        return "this photograph was read as having nothing in it to judge"
    detail = _text(fields.get("image_quality")) if fields else ""
    if detail:
        return f"this photograph was read as {detail.replace('_', ' ')}"
    return f"this photograph is {reading}"


# --- which rung each side reads --------------------------------------------------
#
# What is left of the stage on this row. It feeds `progress` and nothing else: the
# rung the site is AT is answered from every photograph of the site by
# `app/core/site_progress.py`, not from a pair.


def _stage_of(fields: Optional[Dict[str, Any]]) -> Optional[str]:
    """One side's stage, or None when the side says nothing about building work."""
    if not fields:
        return None
    if fields.get("construction_present") is False:
        return "not_a_construction_site"
    stage = _text(fields.get("construction_stage"))
    return stage or None


def _version_of(fields: Optional[Dict[str, Any]]) -> Optional[int]:
    """Which stage-definitions version read this side.

    A stored scene row carries `stage_prompt_version`, NULL meaning the built-in
    ladder. A questionnaire that has not been stored yet has no such key and was
    read under the version in force now.
    """
    if fields and "stage_prompt_version" in fields:
        return fields.get("stage_prompt_version") or 0
    from app.core.stage_ladder import current

    return current().version


_EQUIPMENT_PHRASES = {
    "mixer": "concrete mixer on site",
    "crane": "crane on site",
    "excavator_jcb": "excavator on site",
    "ladder": "ladder in use",
    "generator": "generator on site",
    "hand_tools": "hand tools in use",
}

_STRUCTURE_PHRASES = {
    "tmt_bars": "reinforcement bar",
    "coils": "steel coil stock",
    "sections_angles": "steel sections and angles",
    "wire_mesh": "welded wire mesh",
    "sheets": "sheet steel",
    "mixed": "mixed steel forms",
}

# Materials that say something about what the structure IS, as opposed to what is
# stacked next to it. `sand` and `paint` are stock; brick and block are the wall.
_STRUCTURAL_MATERIALS = {
    "bricks": "brick construction",
    "blocks": "block construction",
    "steel_sections": "steel framing",
    "tmt_bars_rods": "reinforced concrete",
    "roofing_sheets": "sheet roofing",
    "timber": "timber elements",
}


def _structural_observations(upload: Optional[Dict[str, Any]]) -> List[str]:
    """What the structure visibly IS **in the upload**. Nothing calculated.

    The refusal in `verdict_model.STRUCTURAL_CALCULATION_BASIS` is why this reads
    material and form and stops there: adequacy, capacity and safety factor need
    drawings, a material specification and dimensions, and none of the three is in
    a photograph or in a questionnaire about one.
    """
    if not upload:
        return []
    found: List[str] = []
    phrase = _STRUCTURE_PHRASES.get(_text(upload.get("steel_form")))
    if phrase and upload.get("steel_visible") is True:
        found.append(phrase)
    for value in _list(upload.get("materials_present")):
        named = _STRUCTURAL_MATERIALS.get(value)
        if named:
            found.append(named)
    storeys = _int(upload.get("storeys_visible"))
    if storeys:
        found.append(f"{storeys} storey{'s' if storeys != 1 else ''} visible")
    return _unique(found)[:6]


# --- is there a timeline here at all ---------------------------------------------


def site_radius_m(given: Optional[float] = None) -> float:
    """How far apart two visit fixes may be and still be one site.

    `SITE_CLUSTER_RADIUS_M`, the same number `site_progress` joins a site's
    visits on, so "one site" means one thing in this service rather than two.
    Read lazily and never at import: this module is arithmetic over stored
    values, and a settings object built at import time is a settings object a
    test cannot replace.

    `given` overrides it, which is what lets a caller that already holds settings
    pass them in rather than have this reach for them again.
    """
    if given is not None:
        try:
            return float(given)
        except (TypeError, ValueError):
            pass
    try:
        from app.config import get_settings

        return float(get_settings().site_cluster_radius_m)
    except Exception:
        # The declared default. A missing settings object must not silently turn
        # the guard off -- that is the bug this function exists to stop.
        return 150.0


def mismatch_bar(given: Optional[float] = None) -> float:
    """Below this, two photographs of one spot look nothing like each other.

    `FRAUD_MISMATCH_THRESHOLD`, and deliberately not a number of its own. It is
    the only empirically fitted "these are not alike" line in the service:
    `scripts/analyze_thresholds.py` reads it off the 1st percentile of the
    same-user-FAR-APART similarity distribution -- how unlike two genuinely
    unrelated visits normally look -- rather than guessing it. And `fraud_service`
    stage 1 already draws this exact rule with it, worded "same location,
    unrecognisable picture". A second number here would be a guess sitting beside
    a measurement.

    One caveat worth stating rather than assuming: it was fitted on the fraud
    service's cosines, and this reads the comparison cosine over the mirrored
    vectors. Almost certainly the same distribution, and
    `scripts/area_disagreement_report.py` prints this corpus's own percentiles so
    the line can be checked rather than trusted.
    """
    if given is not None:
        try:
            return float(given)
        except (TypeError, ValueError):
            pass
    try:
        from app.config import get_settings

        return float(get_settings().fraud_mismatch_threshold)
    except Exception:
        return 0.55


def area_agreement_floor(given: Optional[float] = None) -> float:
    """How much of the questionnaire two photographs of one spot must agree on.

    `VERDICT_AREA_AGREEMENT_FLOOR`, and it is the one number in this rule nobody
    has measured -- the other two are reused precisely so that this is the only
    one. It ships at the neutral half because a number invented here would be
    indistinguishable from a fitted one, and
    `scripts/area_disagreement_report.py` is what moves it.

    0 turns the questionnaire half of the rule off. Since the cosine alone can
    never reach `disagrees` -- it takes two signals -- 0 disables the finding
    without touching `FLAG_RULES`.
    """
    if given is not None:
        try:
            return float(given)
        except (TypeError, ValueError):
            pass
    try:
        from app.config import get_settings

        return float(get_settings().verdict_area_agreement_floor)
    except Exception:
        return 0.5


def same_ground(
    distance_m: Optional[float] = None, radius_m: Optional[float] = None
) -> Optional[bool]:
    """Whether the two visit fixes can be one site. None when nothing says.

    Three-state on purpose, and the third state is the common one: a visit row
    without a fix, or a pair whose visits were never read, has no distance, and
    "we do not know how far apart these were" must not read as "they are the same
    ground". Only a measured distance past the radius is a definite no.

    A radius of 0 or less turns the guard off, which is the escape hatch for an
    install whose fixes are not to be trusted at all.
    """
    if distance_m is None:
        return None
    radius = site_radius_m(radius_m)
    if radius <= 0:
        return None
    try:
        metres = float(distance_m)
    except (TypeError, ValueError):
        return None
    return metres <= radius


def _elsewhere_note(distance_m: Optional[float], radius: float) -> str:
    """Why there is nothing to compare against. Names the number, so it checks."""
    try:
        metres = float(distance_m or 0.0)
    except (TypeError, ValueError):
        metres = 0.0
    far = f"{metres / 1000.0:,.0f} km" if metres >= 1000.0 else f"{metres:,.0f} m"
    return (
        f"The two visits were logged {far} apart, past the {radius:,.0f} m a single site "
        f"spans, so the second is not an earlier photograph of this one and there is "
        f"nothing here to compare it against. That is not a finding that the site is "
        f"unchanged."
    )


# --- has it moved on ------------------------------------------------------------


def derive_progress(
    left: Optional[Dict[str, Any]],
    right: Optional[Dict[str, Any]],
    left_date: Optional[str] = None,
    right_date: Optional[str] = None,
    *,
    distance_m: Optional[float] = None,
    radius_m: Optional[float] = None,
) -> Tuple[str, str]:
    """Whether the site moved on, and the sentence a reviewer can check.

    Subtraction over `stage_model.LADDER`, which orders the stages in the order
    the work happens. What makes it arithmetic rather than judgement is that both
    inputs were already decided: each side's stage came off its questionnaire and
    each side's date off its visit row.

    **The subtraction only means anything over one site**, which is what
    `distance_m` is here for. Two houses eight hundred kilometres apart that both
    read `structural_frame` are not a site that has stalled; they are two
    buildings at the same stage, and `no_change` said the first about the second
    for every such pair a reviewer put on the screen. Past the site radius the
    answer is `no_earlier_photograph` -- nothing to compare against -- and the
    note says how far apart the two fixes were, so the reader can check it.

    **It is not a delay finding and must never be read as one.** There is no
    expected duration for any stage anywhere in this service -- `stage_model`
    refuses to invent one -- so `no_change` means the building looks the same as
    it did, and what that means about the project is the reader's call.
    """
    if same_ground(distance_m, radius_m) is False:
        return "no_earlier_photograph", _elsewhere_note(distance_m, site_radius_m(radius_m))

    left_stage, right_stage = _stage_of(left), _stage_of(right)
    if "not_a_construction_site" in (left_stage, right_stage) and not (
        is_ladder_stage(left_stage) or is_ladder_stage(right_stage)
    ):
        return (
            "not_a_construction_site",
            "Neither photograph was read as showing building work, so there is no stage to "
            "have moved on from.",
        )

    older, newer, older_date, newer_date = _by_date(
        left, right, left_date, right_date
    )
    # The words each reading stored, and what those stages are called now. A stage
    # renamed since the older photograph was read is the same stage, and must not
    # make that reading look as though it sits nowhere on the ladder.
    older_read, newer_read = _stage_of(older), _stage_of(newer)
    older_stage, newer_stage = live_name(older_read), live_name(newer_read)

    if not (is_ladder_stage(older_stage) and is_ladder_stage(newer_stage)):
        if is_ladder_stage(newer_stage) or is_ladder_stage(older_stage):
            known = newer_stage if is_ladder_stage(newer_stage) else older_stage
            return (
                "no_earlier_photograph",
                f"Only one of the two carries a stage on the ladder ({stage_label(known)}), so "
                f"there is nothing earlier to compare it against. That is not a finding that "
                f"the site is unchanged.",
            )
        return (
            "indeterminate",
            "Neither photograph's stored reading puts the site at a stage on the ladder, so "
            "whether it has moved on cannot be told from what is on file.",
        )

    if older_date is None or newer_date is None or older_date == newer_date:
        if older_stage == newer_stage:
            return (
                "indeterminate",
                f"Both photographs read as {stage_label(newer_stage)}, but without two "
                f"different dates there is no earlier and later to compare.",
            )
        return (
            "indeterminate",
            f"The two read as {stage_label(older_stage)} and {stage_label(newer_stage)}, but "
            f"without two different dates there is no way to say which came first.",
        )

    # Not `stage_index(newer) - stage_index(older)` over today's ladder. A stage
    # added between the two answers since the older photograph was read is a stage
    # that photograph was never offered, and subtracting across it produced a
    # "regressed" that put a false `not_progressing` flag on the verdict.
    step = comparable(older_read, _version_of(older), newer_read, _version_of(newer))
    if step is None:
        return (
            "indeterminate",
            f"The site reads as {stage_label(older_stage)} on {older_date} and "
            f"{stage_label(newer_stage)} on {newer_date}, but the stages between those two "
            f"were changed after the earlier photograph was read, so their positions cannot "
            f"be compared.",
        )
    when = f"between {older_date} and {newer_date}"
    if step > 0:
        return (
            "progressed",
            f"The site reads as {stage_label(older_stage)} on {older_date} and "
            f"{stage_label(newer_stage)} on {newer_date}.",
        )
    if step == 0:
        return (
            "no_change",
            f"The site reads as {stage_label(newer_stage)} on both dates, {when}, with no "
            f"change in the stage between them.",
        )
    return (
        "regressed",
        f"The site reads as {stage_label(older_stage)} on {older_date} but only "
        f"{stage_label(newer_stage)} on {newer_date} -- the later photograph is EARLIER on "
        f"the ladder, which usually means it is of somewhere else.",
    )


# --- same spot, and yet not the same place ---------------------------------------
#
# The inverse of `too_similar`, and the reason it needs three signals rather than
# one: a low cosine on its own is the commonest thing in this corpus. Two
# photographs of one frontage, one from the gate and one from the road, read 0.80.
# Disagreeing questionnaires on their own are one shop read twice, from inside
# once and outside once. Either alone would put most of the table on a worklist,
# so a finding here takes TWO independent signals out of three.
#
# The three, and what each is worth:
#
#   the cosine       what layer two already measured. Cheap, and noisy at the
#                    low end for reasons that have nothing to do with fraud.
#   the place        what the questionnaire says the place IS. Durable across
#                    visits -- a frontage does not become rural.
#   the conditions   Section G. Two photographs at one spot ON ONE DAY cannot
#                    disagree about the light, the sky, the weather or the
#                    ground. Across two dates they can and routinely do, which
#                    is why this signal is admissible on a same-date pair ONLY.

# What the place IS. Compared by family rather than by equality, because a shop
# photographed from the forecourt and from under its own awning is one place and
# two different words for it.
_SUBJECT_FAMILY = {
    "dealer_shop_exterior": "shop",
    "dealer_shop_interior": "shop",
    "material_stock": "shop",
    "construction_site": "site",
    "completed_building": "site",
    # These say nothing about a place, so they drop the field rather than
    # disagreeing with whatever the other side said.
    "person_only": None,
    "document_or_screen": None,
    "vehicle": None,
    "other": None,
    "unusable": None,
}
_SETTING_FAMILY = {
    "outdoor": "outside",
    "covered_outdoor": "outside",
    "indoor": "inside",
    "indeterminate": None,
}
# The capture conditions, likewise. A cloud passing is not a different place, and
# rain turning `soil_earth` into `mud` is not either.
_LIGHT_FAMILY = {
    "daylight_bright": "day",
    "daylight_overcast": "day",
    "indoor_natural": "inside",
    "indoor_artificial": "inside",
    "dusk_dawn": "low",
    "night_artificial": "dark",
    "dark": "dark",
}
_SKY_FAMILY = {
    "clear": "open",
    "partly_cloudy": "open",
    "overcast": "closed",
    "hazy": "closed",
    "not_visible": None,
}
_GROUND_FAMILY = {
    "concrete": "paved",
    "tiled": "paved",
    "asphalt": "paved",
    "soil_earth": "bare",
    "mud": "bare",
    "sand": "bare",
    "gravel": "bare",
    "grass": "green",
    "indoor_floor": "inside",
    "not_visible": None,
}
# Ordered, so neighbouring values agree: a partial view reads one band low, and
# midday shades into afternoon.
_FOOTPRINT_ORDER = (
    "under_500_sqft", "500_1500_sqft", "1500_4000_sqft", "4000_10000_sqft",
    "over_10000_sqft",
)
_TIME_ORDER = ("morning", "midday", "afternoon", "evening", "night")


def _same_family(left: Any, right: Any, family: Dict[str, Optional[str]]) -> Optional[bool]:
    """Whether two readings fall in one family. None when either says nothing."""
    one, two = _text(left).lower(), _text(right).lower()
    if not one or not two or one not in family or two not in family:
        return None
    first, second = family[one], family[two]
    if first is None or second is None:
        return None
    return first == second


def _same_exact(left: Any, right: Any, *, silent=("indeterminate",)) -> Optional[bool]:
    """Equality, with the values that mean "could not tell" dropping the field."""
    one, two = _text(left).lower(), _text(right).lower()
    if not one or not two or one in silent or two in silent:
        return None
    return one == two


def _adjacent(left: Any, right: Any, order: Tuple[str, ...], span: int = 1) -> Optional[bool]:
    """Whether two ordered readings are within `span` rungs of each other."""
    one, two = _text(left).lower(), _text(right).lower()
    if one not in order or two not in order:
        return None
    return abs(order.index(one) - order.index(two)) <= span


def _tokens(*values: Any) -> set:
    """The words in a shop name or a signboard, lowercased, punctuation dropped.

    Compared as a bag of words rather than as a string: the model transcribes the
    same board with different spacing and different line breaks between two looks
    at it, and none of that is a different shop.
    """
    found = set()
    for value in values:
        for word in "".join(
            character if character.isalnum() else " " for character in _text(value).lower()
        ).split():
            if len(word) > 1:
                found.add(word)
    return found


def _place_agreement(
    upload: Dict[str, Any], reference: Dict[str, Any]
) -> Tuple[Optional[float], List[str]]:
    """How much the two questionnaires agree about what the place IS.

    Every reading here is durable across visits, so this is admissible whatever
    the two dates are. A field neither side answered drops out of the average
    rather than scoring zero -- the lesson `scene_match.jaccard` already learnt:
    fields that distinguished nothing were pulling the mean towards agreement and
    the number stopped separating anything.
    """
    from app.core.scene_match import jaccard

    scored: List[Tuple[str, Optional[bool]]] = [
        ("primary_subject", _same_family(
            upload.get("primary_subject"), reference.get("primary_subject"), _SUBJECT_FAMILY)),
        ("setting", _same_family(
            upload.get("setting"), reference.get("setting"), _SETTING_FAMILY)),
        ("locale", _same_exact(upload.get("locale"), reference.get("locale"))),
        ("structural_system", _same_exact(
            upload.get("structural_system"), reference.get("structural_system"))),
        ("footprint_band", _adjacent(
            upload.get("footprint_band"), reference.get("footprint_band"), _FOOTPRINT_ORDER)),
    ]

    # The board is the strongest site-identity evidence there is, but a shop with
    # no board is not a disagreement -- so an empty side drops the field.
    left_words = _tokens(upload.get("shop_name_text"), upload.get("signboard_text"))
    right_words = _tokens(reference.get("shop_name_text"), reference.get("signboard_text"))
    if left_words and right_words:
        overlap = len(left_words & right_words) / len(left_words | right_words)
        scored.append(("signage_text", overlap >= 0.5))

    brands = jaccard(upload.get("brands_visible"), reference.get("brands_visible"))
    if brands is not None:
        scored.append(("brands_visible", brands >= 0.5))

    return _tally(scored)


def _condition_agreement(
    upload: Dict[str, Any], reference: Dict[str, Any]
) -> Tuple[Optional[float], List[str]]:
    """How much the two agree about the light, the sky, the weather, the ground.

    **Only ever called for a pair filed on ONE date.** These readings are free to
    move between two dates and routinely do: a morning photograph and an evening
    photograph of one site disagree about three of them and are the same place.
    Calling this on a two-date pair is the false positive this rule is most likely
    to produce, which is why the date test is the caller's and not a flag in here.
    """
    scored: List[Tuple[str, Optional[bool]]] = [
        ("lighting_condition", _same_family(
            upload.get("lighting_condition"), reference.get("lighting_condition"),
            _LIGHT_FAMILY)),
        ("time_of_day_estimate", _adjacent(
            upload.get("time_of_day_estimate"), reference.get("time_of_day_estimate"),
            _TIME_ORDER)),
        ("sky_condition", _same_family(
            upload.get("sky_condition"), reference.get("sky_condition"), _SKY_FAMILY)),
        ("weather_signs", _same_exact(
            upload.get("weather_signs"), reference.get("weather_signs"))),
        ("ground_surface", _same_family(
            upload.get("ground_surface"), reference.get("ground_surface"), _GROUND_FAMILY)),
        ("vegetation_present", _same_exact(
            upload.get("vegetation_present"), reference.get("vegetation_present"), silent=())),
    ]

    # Shadows only mean something in daylight. Indoors and at night the answer is
    # a property of the lighting, not of the place.
    outdoors = (
        _LIGHT_FAMILY.get(_text(upload.get("lighting_condition")).lower()) == "day"
        and _LIGHT_FAMILY.get(_text(reference.get("lighting_condition")).lower()) == "day"
    )
    if outdoors:
        scored.append(("shadows_visible", _same_exact(
            upload.get("shadows_visible"), reference.get("shadows_visible"), silent=())))

    return _tally(scored)


def _tally(scored: List[Tuple[str, Optional[bool]]]) -> Tuple[Optional[float], List[str]]:
    """The share of readable fields that agreed, and which ones did not."""
    read = [(name, agreed) for name, agreed in scored if agreed is not None]
    if not read:
        return None, []
    agreed = sum(1 for _, one in read if one)
    return agreed / len(read), [name for name, one in read if not one]


def _metres(distance_m: Optional[float]) -> str:
    """A distance a person reads. Kilometres past a couple, metres below.

    "891000 m apart" is a number a reviewer has to convert before it means
    anything, and the note exists to be read at a glance.
    """
    try:
        metres = float(distance_m)
    except (TypeError, ValueError):
        return "an unknown distance"
    if metres >= 2000:
        return f"{metres / 1000:.0f} km"
    return f"{metres:.0f} m"


def derive_area_agreement(
    upload: Optional[Dict[str, Any]],
    reference: Optional[Dict[str, Any]],
    *,
    left_date: Optional[str] = None,
    right_date: Optional[str] = None,
    similarity: Optional[float] = None,
    distance_m: Optional[float] = None,
    radius_m: Optional[float] = None,
    bar: Optional[float] = None,
    floor: Optional[float] = None,
) -> Tuple[str, Optional[str]]:
    """Whether two photographs logged at one spot are of one place.

    **The distance runs the opposite way round here from `derive_progress`, and
    that is deliberate.** There, the distance is a VETO on a finding that stands
    on its own two stages, so a pair with no fix lets the reading through -- there
    is a test pinning exactly that. Here closeness IS the premise: without a
    measured distance there is no "same spot" to contradict, so no fix means no
    finding. Anyone tempted to make the two consistent will invert this rule.

    Takes two of three signals, never one. See the section comment above for why.
    """
    ground = same_ground(distance_m, radius_m)
    if ground is False:
        radius = site_radius_m(radius_m)
        return "not_one_area", (
            f"The two visits are {_metres(distance_m)} apart, further than the {radius:.0f} m "
            f"a single site spans, so these are not two photographs of one spot and there is "
            f"nothing here to disagree about."
        )
    if ground is None:
        return "indeterminate", (
            "Whether these two were logged at one spot cannot be told -- one of the visits "
            "carries no fix. That is missing evidence, not a finding."
        )
    if not upload or not reference:
        return "indeterminate", (
            "One of the two photographs has no stored reading, so there is nothing to set "
            "against the other."
        )

    place, place_differ = _place_agreement(upload, reference)
    left_day, right_day = _day(left_date), _day(right_date)
    same_day = bool(left_day) and left_day == right_day
    conditions, condition_differ = (
        _condition_agreement(upload, reference) if same_day else (None, [])
    )

    cut, line = mismatch_bar(bar), area_agreement_floor(floor)
    signals = [
        None if similarity is None else float(similarity) <= cut,
        None if place is None else place < line,
        None if conditions is None else conditions < line,
    ]
    read = [one for one in signals if one is not None]
    if not read:
        return "indeterminate", (
            "Neither photograph carries enough of a reading, and there is no similarity "
            "between them on file, so whether they are of one place cannot be told."
        )
    against = sum(1 for one in read if one)

    metres = _metres(distance_m)
    alike = "unknown" if similarity is None else f"{float(similarity) * 100:.0f}%"
    differ = _unique(place_differ + condition_differ)[:3]
    named = ", ".join(differ) if differ else "nothing in particular"

    if against >= 2:
        return "disagrees", _text(
            f"Logged {metres} apart, but the two photographs are {alike} alike and disagree "
            f"about the place: {named}. Two photographs of one spot do not read like this. "
            f"A reason to look, not proof of anything."
        )[:240]
    if against == 1:
        return "partly_agrees", _text(
            f"Logged {metres} apart and {alike} alike. One reading out of "
            f"{len(read)} says these are not the same place ({named}); the rest do not agree "
            f"with it, and one on its own is not a finding."
        )[:240]
    return "agrees", None


def _day(value: Optional[str]) -> Optional[datetime]:
    """One visit date as a date, or None. `YYYY-MM-DD` and nothing else.

    `visit_db` normalises to that spelling, and a value that is not it -- an empty
    cell, a timestamp from somewhere else, a malformed string -- is no date at
    all here rather than a guess at one.
    """
    text = _text(value)[:10]
    if len(text) != 10:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None


# --- one dealer, and a photograph that looks like none of theirs -----------------
#
# **The same dealer's photographs are supposed to look alike.** An IHB owner is one
# house, and every visit photographs it again: a second picture that resembles the
# first is the visit working as intended, not a reuse. What does not belong is the
# photograph that looks like NONE of the dealer's other photographs -- a picture of
# somewhere else, filed against this account.
#
# **Two signals, and both have to fail.** The cosine alone is swayed by the face,
# which is most of a visit selfie; the questionnaire alone is swayed by a stage
# that moved on. So a photograph is `too_different` only when its closest image
# match AND its closest scene match among the dealer's photographs are both below
# their bars. Each is the best over all of them, so one good match clears it.
#
# Measured 2026-09-17 over 1,916 stored photographs with at least one other
# photograph on the same account. A photograph of somewhere else was stood in for
# by the same number of photographs drawn from other accounts:
#
#   rule                          own flagged   other account   same field user,
#                                                               other account
#   cosine < 0.75 & scene < 0.70       3.0%          22.0%           11.2%
#   cosine < 0.75 & scene < 0.75       5.1%          35.0%           17.1%
#   blended score < 0.65               2.8%          16.4%            6.9%
#
# "Own flagged" is an upper bound on false flags: an account's photographs on
# file are not certified honest. The last column is the hard case -- one field
# user's selfie from another client -- and the face is why it mostly passes.

DEALER_READINGS: Tuple[str, ...] = (
    "matches",
    "too_different",
    "no_earlier_photograph",
    "indeterminate",
)


@dataclass
class DealerMatch:
    """How the upload stands against the dealer's other photographs."""

    reading: str = "indeterminate"
    note: Optional[str] = None
    photos: int = 0
    # The best of each signal, over every one of the dealer's photographs.
    similarity: Optional[float] = None
    scene_agreement: Optional[float] = None
    # The candidate index of the closest image match, so a verdict raised on
    # this reading can be filed against a real pair.
    closest: Optional[int] = None

    def fields(self) -> Dict[str, Any]:
        return {
            "dealer_match": self.reading,
            "dealer_match_note": self.note,
            "dealer_photos": self.photos,
            "dealer_similarity": self.similarity,
            "dealer_scene_agreement": self.scene_agreement,
        }


def dealer_bars(
    similarity: Optional[float] = None, scene: Optional[float] = None
) -> Tuple[float, float]:
    """`DEALER_MISMATCH_SIMILARITY` and `DEALER_MISMATCH_SCENE_AGREEMENT`.

    Either at 0 switches the finding off: nothing is ever below 0.
    """
    defaults = (0.75, 0.70)
    try:
        from app.config import get_settings

        settings = get_settings()
        defaults = (
            float(settings.dealer_mismatch_similarity),
            float(settings.dealer_mismatch_scene_agreement),
        )
    except Exception:
        pass
    return (
        defaults[0] if similarity is None else float(similarity),
        defaults[1] if scene is None else float(scene),
    )


def derive_dealer_match(
    upload: Optional[Dict[str, Any]],
    others: Sequence[Tuple[int, Optional[float], Optional[Dict[str, Any]]]],
    *,
    similarity_bar: Optional[float] = None,
    scene_bar: Optional[float] = None,
) -> DealerMatch:
    """The upload against every other photograph on its dealer's account.

    `others` is `(candidate index, cosine, questionnaire)` per photograph, and
    must already exclude byte-identical files: a file is not evidence about
    itself, and `judgement.by_identity` answers that case on its own.
    """
    from app.core.scene_match import questionnaire_agreement

    photos = len(others)
    if not photos:
        return DealerMatch(
            reading="no_earlier_photograph",
            note="No other photograph of this dealer is on file, so there is nothing to set "
                 "this one against. That is not a finding.",
        )

    scored = [(index, cosine) for index, cosine, _ in others if cosine is not None]
    scenes = [
        agreement
        for agreement in (
            questionnaire_agreement(upload, fields).agreement for _, _, fields in others
        )
        if agreement is not None
    ]
    best_index, best_cosine = max(scored, key=lambda one: one[1]) if scored else (None, None)
    best_scene = max(scenes) if scenes else None
    found = DealerMatch(
        photos=photos,
        similarity=None if best_cosine is None else round(float(best_cosine), 4),
        scene_agreement=None if best_scene is None else round(best_scene, 4),
        closest=best_index,
    )

    image_words = "no image reading" if best_cosine is None else f"{best_cosine:.0%} alike by image"
    scene_words = "no scene reading" if best_scene is None else f"{best_scene:.0%} of its scene readings shared"
    closest = f"the closest of this dealer's {photos} other photograph(s) is {image_words}, {scene_words}"
    if best_cosine is None or best_scene is None:
        found.reading = "indeterminate"
        found.note = _text(
            f"Only one of the two comparisons could be made -- {closest} -- and this check "
            f"takes both. That is missing evidence, not a finding."
        )[:300]
        return found

    cut, line = dealer_bars(similarity_bar, scene_bar)
    if best_cosine < cut and best_scene < line:
        found.reading = "too_different"
        found.note = _text(
            f"Looks like none of this dealer's other photographs: {closest}, below the "
            f"{cut:.0%} and {line:.0%} one dealer's photographs read. A reason to look, not "
            f"proof of anything."
        )[:300]
        return found
    found.reading = "matches"
    found.note = _text(closest[0].upper() + closest[1:] + ".")[:300]
    return found


# --- people, activity, protective equipment --------------------------------------

_ACTIVITY = {
    "active_work": "active_work",
    "idle": "idle",
    "no_workers": "no_workers",
}


def _site_activity(upload: Optional[Dict[str, Any]]) -> Tuple[str, Optional[str]]:
    """What is happening **in the upload**, and one sentence about it.

    It used to take the busiest reading across both photographs, on the argument
    that one picture showing work under way is not undone by a second showing an
    empty frontage. True of two pictures of one visit; wrong here, because the
    second picture is a reference from another visit -- so an idle shopfront
    filed today reported `active_work` because somebody was working in a
    photograph from March.

    The layer-two rule holds unchanged: describe by what people are doing, never
    by who they are. Nothing in this function reads a name, a face count or a
    gender, and nothing that does may be added to it.
    """
    if not upload:
        return "indeterminate", None
    reading = _ACTIVITY.get(_text(upload.get("work_activity")))
    if reading is None:
        if upload.get("construction_present") is False:
            return "not_a_site", None
        return "indeterminate", None
    if reading == "active_work":
        trades = _unique(
            _EQUIPMENT_PHRASES.get(value) for value in _list(upload.get("equipment_present"))
        )
        return reading, (
            "Work is under way; " + ", ".join(trades[:3]) + "."
            if trades else "Work is under way in this photograph."
        )
    if reading == "idle":
        return reading, "People are present but no work is under way."
    return reading, None


def _workers(upload: Optional[Dict[str, Any]]) -> Optional[int]:
    """How many people appear to be working **in the upload**, or null.

    Null unless the upload itself read `people_activity` as `working`: the
    field's own note is that a count is null "when you cannot tell them apart
    from bystanders", and a questionnaire that recorded people standing or posing
    has said precisely that it cannot.

    The reference's count is not folded in, and taking the larger of the two --
    which this used to do -- was the clearest version of the bug: it reported a
    workforce for this visit that was photographed at another one.
    """
    if not upload or _text(upload.get("people_activity")) != "working":
        return None
    return _int(upload.get("people_count"))


def _protective_kit(upload: Optional[Dict[str, Any]]) -> str:
    """Whether the people at work **in the upload** are wearing protective kit.

    **Not a field any more, and not a flag.** `ppe` and `ppe_note` were columns
    of the verdict and both are gone: a helmet is not evidence about whether a
    visit record describes the visit it is filed against. What survives is this,
    a private reading with one caller -- `_safety` -- so the wider safety answer
    still means something.

    It reads the layer-two observation on the UPLOAD only, and both halves of
    that matter. `ppe_observed` is what the questionnaire recorded about the
    photograph, so nothing is re-inferred here; and reading the upload alone is
    what stops a helmetless crew photographed three months ago, by another field
    user, at another visit, saying anything about THIS one.

    Read only where somebody is actually working: `nobody_at_work` is not a gap
    in practice. An empty `ppe_observed` is a definite negative rather than a
    silence -- the questionnaire's own note is "empty list when nobody is wearing
    any" -- which is what makes `not_worn` a reading and not a guess.
    """
    if not upload:
        return "indeterminate"
    working = (
        _text(upload.get("people_activity")) == "working"
        and (_int(upload.get("people_count")) or 0) > 0
    )
    if not working:
        return "nobody_at_work"
    return "worn" if _list(upload.get("ppe_observed")) else "not_worn"


def _safety(activity: str, upload: Optional[Dict[str, Any]]) -> Tuple[str, List[str]]:
    """The safety reading for the upload, and the observations behind it.

    The protective-equipment reading used to be a field of the verdict in its own
    right and was handed in here. It is neither now -- see `_protective_kit` --
    so this derives it, and this is the only place it is used.

    Everything read is about **the photograph being reviewed**. The reference is
    another visit, very often months old and filed by somebody else, and its
    site's practice is not this record's subject.
    """
    ppe = _protective_kit(upload)
    observations: List[str] = []
    if upload:
        if upload.get("scaffolding_present") is True:
            observations.append("scaffolding standing on site")
        if upload.get("formwork_present") is True:
            observations.append("formwork or shuttering in place")
        if "ladder" in _list(upload.get("equipment_present")):
            observations.append("a ladder in use")

    if ppe in ("not_worn", "partly_worn"):
        observations.insert(0, "protective equipment not being worn where work is going on")
        return "gaps_visible", _unique(observations)[:6]
    if ppe == "worn":
        return "no_gaps_visible", _unique(observations)[:6]
    if activity in ("no_workers", "not_a_site") or ppe == "nobody_at_work":
        return "nobody_at_work", _unique(observations)[:6]
    return "not_visible", _unique(observations)[:6]


# --- putting one verdict together ------------------------------------------------

# How the model's pair verdict answers "is this one place". Derived from the
# decision rather than from a second threshold: `same_site` restates the pair
# call in the vocabulary the screen filters on, and a rule of its own here would
# be a second opinion that could contradict the first.
_SAME_SITE = {
    "same_photo": "same_site",
    "same_place": "same_site",
    "close": "indeterminate",
    "different": "different_sites",
    "indeterminate": "indeterminate",
    "not_comparable": "indeterminate",
}


def derive(
    upload_fields: Optional[Dict[str, Any]],
    reference_fields: Optional[Dict[str, Any]],
    *,
    left_date: Optional[str] = None,
    right_date: Optional[str] = None,
    pair: Optional[str] = None,
    reason: Optional[str] = None,
    distance_m: Optional[float] = None,
    radius_m: Optional[float] = None,
    similarity: Optional[float] = None,
    dealer: Optional[DealerMatch] = None,
) -> Dict[str, Any]:
    """Every derived field for one row. Pure, and free.

    `scene_agreement` and `scene_differences` compare the two whole stored
    questionnaires, beside layer two's cosine: the image and the scene, not the
    image alone. `dealer` is the upload against all of its dealer's photographs,
    computed by the caller because it needs every candidate, not one.

    **The first argument is the photograph being judged and the second is only
    evidence about it.** Every observation below reads `upload_fields`; the
    reference reaches exactly two answers -- `progress`, which needs an earlier
    picture of the site to mean anything, and `area_agreement`, which is a
    contradiction between the two by definition. `quality_right` is filled and
    stored because the column exists, and `FLAG_RULES` does not read it.

    `pair` and `reason` are the model's answers, folded in so `same_site` and
    `summary` restate the decision rather than inventing a second one. Both are
    optional: a pair the model never judged still derives its whole observation
    half, which is what lets every comparison on an upload carry a full safety and
    activity reading for nothing.

    `distance_m` is the metres between the two visit fixes and it reaches exactly
    two answers -- `progress`, which is about a place over time, and
    `area_agreement`, which is about two photographs claiming one spot. **It deliberately does not touch `same_site`.** Whether the two frames
    show one place is read off what is in them, and a photograph filed twice from
    opposite ends of the country shows one place from two fixes; that is the
    finding this service exists for, and a distance rule over `same_site` would
    erase it. `area_agreement` reads the CONTRADICTION between the frames and the
    fixes rather than overruling either, which is why it is a field of its own.

    `similarity` is layer two's cosine, and it reaches `area_agreement` alone. It
    is one of three signals there and never decides on its own -- see the section
    comment over `derive_area_agreement`.
    """
    upload = upload_fields or None
    reference = reference_fields or None

    quality_left = derive_quality(upload)
    quality_right = derive_quality(reference)

    progress, progress_note = derive_progress(
        upload, reference, left_date, right_date, distance_m=distance_m, radius_m=radius_m
    )
    area_agreement, area_note = derive_area_agreement(
        upload, reference,
        left_date=left_date, right_date=right_date,
        similarity=similarity, distance_m=distance_m, radius_m=radius_m,
    )
    activity, activity_note = _site_activity(upload)
    safety, safety_observations = _safety(activity, upload)
    from app.core.scene_match import questionnaire_agreement

    scene = questionnaire_agreement(upload, reference)

    derived: Dict[str, Any] = {
        "quality_left": quality_left,
        "quality_right": quality_right,
        "quality_note": _quality_note(quality_left, upload),
        "same_site": _SAME_SITE.get(_text(pair), "indeterminate"),
        "scene_agreement": None if scene.agreement is None else round(scene.agreement, 4),
        "scene_differences": scene.differing_fields,
        **(dealer or DealerMatch()).fields(),
        "progress": progress,
        "progress_note": progress_note,
        "area_agreement": area_agreement,
        "area_note": area_note,
        "structural_observations": _structural_observations(upload),
        "safety_compliance": safety,
        "safety_observations": safety_observations,
        "site_activity": activity,
        "workers_visible": _workers(upload),
        "activity_note": activity_note,
    }
    derived["summary"] = _summary(derived, reason, upload)
    return derived


def _summary(
    derived: Dict[str, Any], reason: Optional[str], upload: Optional[Dict[str, Any]]
) -> str:
    """Two to four sentences for a reviewer who will read nothing else.

    Assembled rather than written, which is the trade this whole module makes:
    a generated paragraph is duller than a model's, and it is free, deterministic
    and cannot claim to have seen something that is not on the row.

    About the upload. The reference appears only through the model's one
    sentence, which is where a statement about another photograph belongs -- as
    the evidence for a finding, never as a description of this one.
    """
    sentences: List[str] = []

    subject = _text(upload.get("primary_subject")).replace("_", " ") if upload else ""
    if subject:
        sentences.append(f"This photograph was read as {subject}.")

    # What rung the site is at is not on this row any more, so the summary does
    # not claim one. What it still says is whether the site moved on, and only
    # when the answer is one of the two that raise the flag: `progressed` and
    # `no_earlier_photograph` are the ordinary outcomes and a paragraph reciting
    # them reads as a finding to somebody skimming.
    if derived["progress"] == "not_a_construction_site":
        sentences.append("Neither photograph shows building work.")
    elif derived["progress"] in ("no_change", "regressed") and derived["progress_note"]:
        sentences.append(derived["progress_note"])

    # Ahead of the safety reading: two photographs that are not of the same place
    # is a finding about whether this record describes the visit at all, and that
    # outranks what the photograph shows.
    if derived["area_agreement"] == "disagrees" and derived["area_note"]:
        sentences.append(derived["area_note"])


    if reason:
        sentences.append(reason if reason.endswith(".") else reason + ".")
    elif not sentences:
        sentences.append(
            "Nothing on file about either photograph reaches a finding about this pair."
        )
    return " ".join(sentences)[:600]


# --- small helpers ---------------------------------------------------------------


def _by_date(
    left: Optional[Dict[str, Any]],
    right: Optional[Dict[str, Any]],
    left_date: Optional[str],
    right_date: Optional[str],
):
    """The pair in date order: older first. Unchanged when a date is missing.

    Dates are the `YYYY-MM-DD` strings `visit_db` already normalises to, so a
    string comparison is a date comparison and no parsing is needed.
    """
    older_date, newer_date = _text(left_date) or None, _text(right_date) or None
    if older_date and newer_date and older_date > newer_date:
        return right, left, newer_date, older_date
    return left, right, older_date, newer_date


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _list(value: Any) -> List[str]:
    """A questionnaire list field, however the row stored it.

    `image_scenes` flattens lists to a delimited string, so a row read back is a
    string where a fresh answer is a list, and one function has to take both.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(one).strip() for one in value if str(one).strip()]
    text = str(value).strip()
    if not text:
        return []
    for delimiter in ("|", ";", ","):
        if delimiter in text:
            return [one.strip() for one in text.split(delimiter) if one.strip()]
    return [text]


def _unique(values) -> List[str]:
    """Order-preserving dedup. `dict.fromkeys` rather than a set, for the order."""
    return list(dict.fromkeys(one for one in values if one))
