"""What one site looks like, from every photograph anyone has taken of it.

The questionnaire already answers `construction_stage` for a single image. This
module is the step from *an image* to *a site*: several photographs, taken on
different days by different field users, consolidated into one reading with a
confidence, and then laid out in date order as a progress timeline.

**There is no site table.** That is not an oversight to be worked around; it is
the finding. The CRM database was read end to end -- `SHOW GRANTS` allows three
tables -- and nothing in it identifies a construction site:

  * `dealerhistory.lead_id` is 0 on 3,349,709 of 3,174,622 rows.
  * `project_priority_status` is NULL on 3,023,043 of them.
  * `purpose_of_visit` is the empty string on every row since `DB_MIN_DATE`.
  * `account_type_tbl` has a type 99 named `Project`, and it is disabled
    (`d_status` 1) with no accounts of it.

So a site is constructed here, from the two things the database does hold: the
account a visit was filed against, and where the handset was standing.

**A site is one account plus one place.** `dealer_id` is indexed, so the visits
of an account are an indexed lookup rather than a scan; the coordinates then
split those visits into clusters no wider than `SITE_CLUSTER_RADIUS_M`. That
second half matters because the account is not the site: a Mason/Contractor --
84,971 of them -- works several sites at once, and their visits over a year are
several buildings, not one building photographed from further away. An IHB OWNER,
the largest type at 351,080 accounts, is one house, and their cluster count says
so by coming back as one.

**Four reasons a photograph does not vote**, and each is counted rather than
quietly skipped:

  * The CRM already rejected the selfie. `selfie_status` 2, on 677,912 rows --
    a person looked at that picture and threw it out. Overruling them with a
    vision model is not an improvement.
  * `construction_present` is false. There is nothing being built in it.
  * The stage is `indeterminate`, or null because nothing was under
    construction. The model saying it cannot tell is not a vote for anything.
  * `image_usable` is false.

`renovation` is kept apart from all of it: work on a building that already
stands is a real answer with no position on a new-build ladder, and averaging it
into one would put a repainted house at 40% built.

**Nothing here calls Gemini.** Every answer it reads was paid for once at
ingestion and is read back out of `image_scenes`. A site's stage can therefore
be recomputed as often as anyone likes, and re-read across the whole corpus when
the weighting changes, for the cost of a local query.
"""
from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.geo import haversine_m
from app.core.stage_model import (
    completion_model,
    is_ladder_stage,
    ladder,
    later_stage,
    stage_count,
    stage_index,
    stage_label,
)
from app.core.visit_db import VisitDetail, median_fix

logger = logging.getLogger(__name__)


def _renovation_name() -> Optional[str]:
    """The live stage for work on a building that already stands, found by its role."""
    from app.core.stage_ladder import ROLE_RENOVATION, current

    return current().role_name(ROLE_RENOVATION)


def _fallback_name() -> Optional[str]:
    """The live "cannot tell" stage, found by its role."""
    from app.core.stage_ladder import ROLE_FALLBACK, current

    return current().role_name(ROLE_FALLBACK)

__all__ = [
    "CONFIDENCE_WEIGHT",
    "DROP_REASONS",
    "DealerProgress",
    "Indicators",
    "QUALITY_WEIGHT",
    "SiteCluster",
    "SiteProgressError",
    "SlotPoint",
    "SlotReading",
    "StageObservation",
    "StageReading",
    "TimelinePoint",
    "cluster_visits",
    "consolidate",
    "consolidate_slots",
    "days_in_current_slot",
    "days_in_current_stage",
    "observations_for",
    "observed_slot_days",
    "read_dealer",
    "scope_for",
    "slot_timeline",
    "stage_summary",
    "timeline",
]


class SiteProgressError(RuntimeError):
    """A progress reading could not be produced."""


# How much one image's answer is trusted, from the questionnaire's own two
# self-assessments. Neither number is a fit to anything -- there is no labelled
# set of site stages to fit against -- so they are stated as what they are: a
# blurry photograph is worth about half a sharp one, and an answer the model
# called `low` confidence is worth about a third of one it called `high`. Both
# tables are echoed on every response, so a reader can see the weighting that
# produced the number rather than having to trust it.
CONFIDENCE_WEIGHT: Dict[str, float] = {"high": 1.0, "medium": 0.6, "low": 0.3}
QUALITY_WEIGHT: Dict[str, float] = {
    "sharp": 1.0,
    "slightly_soft": 0.85,
    "blurry": 0.5,
    "very_blurry": 0.2,
}

# The reasons an image is read but not counted. Stated as a tuple so a response
# can carry every one of them with a zero, which is the informative shape: "0
# rejected selfies" is a fact about the site, and an absent key is not.
# `not_ingested` and `no_scene_record` look alike and are not. Measured on
# dealer 233056093: 42 of its links resolve to an `image_id` in `image_urls` with
# `status=success` and `vector_indexed=1`, and not one of them has a row in
# `image_scenes`. Those images were paid for -- the vector exists -- and the
# questionnaire was never recorded for them, which is a different job from
# ingesting them and a different thing for a caller to do about it.
DROP_REASONS: Tuple[str, ...] = (
    "selfie_rejected",
    "no_construction",
    "stage_indeterminate",
    "image_unusable",
    "renovation",
    "duplicate_image",
    "not_ingested",
    "no_scene_record",
)

# A day is the resolution of the timeline. `dealerhistory.date` is a DATE column
# and `entry_timestamp` a TIMESTAMP; two visits on one day are two readings of
# the same day's state of the building, which is one point on a progress curve.
_DAY = "%Y-%m-%d"


def _as_day(value: Any) -> Optional[str]:
    """A visit's date as `YYYY-MM-DD`, or None.

    Takes the DATE, the TIMESTAMP or either as the string the driver handed
    back. The first ten characters are the date in every one of those spellings,
    which is why this is not a full parse: `2026-08-24 06:07:46` and
    `2026-08-24T06:07:46` and `2026-08-24` all answer the same day.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime(_DAY)
    if isinstance(value, date):
        return value.strftime(_DAY)
    text = str(value).strip()
    if len(text) < 10:
        return None
    day = text[:10]
    try:
        datetime.strptime(day, _DAY)
    except ValueError:
        return None
    return day


def _day_number(day: Optional[str]) -> Optional[int]:
    """One day as a day count, for subtracting two of them."""
    if not day:
        return None
    try:
        return datetime.strptime(day, _DAY).toordinal()
    except ValueError:
        return None


# --- one image's contribution -------------------------------------------------


@dataclass
class StageObservation:
    """One photograph of one site, and what it is worth to the reading.

    `weight` is 0 for every observation that did not vote, and `dropped` says
    which of `DROP_REASONS` decided that. An observation is never discarded --
    it is carried through with a zero, because "eleven photographs, of which
    seven were rejected selfies" is a different situation from "four
    photographs" and a reading that cannot tell them apart is not auditable.
    """

    image_id: str
    source_url: str
    visit_day: Optional[str]
    stage: Optional[str]
    weight: float = 0.0
    dropped: Optional[str] = None
    # What the questionnaire said, carried so the response can show its working.
    construction_present: Optional[bool] = None
    subject_confidence: Optional[str] = None
    image_quality: Optional[str] = None
    image_usable: Optional[bool] = None
    selfie_status: Optional[int] = None
    # The corroborating fields. Not inferences -- the questionnaire's own
    # answers, reported so a stage comes with the evidence beside it.
    formwork_present: Optional[bool] = None
    scaffolding_present: Optional[bool] = None
    storeys_visible: Optional[int] = None
    work_activity: Optional[str] = None
    equipment: List[str] = field(default_factory=list)
    materials: List[str] = field(default_factory=list)
    # How big this photograph says the project is, plus the one field that
    # decides how its stage is read. Carried on the observation rather than
    # consolidated separately because they must be weighted by the same trust --
    # a blurry photograph is no better a witness to a building's size than to
    # its stage. See app/core/scope_model.py.
    footprint_band: Optional[str] = None
    storeys_planned: Optional[int] = None
    structural_system: Optional[str] = None

    @property
    def counted(self) -> bool:
        return self.weight > 0.0 and is_ladder_stage(self.stage)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "image_id": self.image_id,
            "source_url": self.source_url,
            "visit_day": self.visit_day,
            "stage": self.stage,
            "weight": round(self.weight, 6),
            "dropped": self.dropped,
            "subject_confidence": self.subject_confidence,
            "image_quality": self.image_quality,
            "selfie_status": self.selfie_status,
            "storeys_visible": self.storeys_visible,
            "work_activity": self.work_activity,
            "footprint_band": self.footprint_band,
            "storeys_planned": self.storeys_planned,
            "structural_system": self.structural_system,
        }

    def scope_reading(self) -> Dict[str, Any]:
        """This observation's size answers, shaped for `consolidate_scope`."""
        return {
            "footprint_band": self.footprint_band,
            "storeys_planned": self.storeys_planned,
            "structural_system": self.structural_system,
            "weight": self.weight,
        }


@dataclass
class Indicators:
    """The corroborating facts behind a consolidated stage.

    Every number here is a count of an answer the questionnaire actually gave,
    over the images that voted. There is deliberately no rule table mapping a
    stage to the indicators it "should" have: the prompt's standing instruction
    is to report only what is visible, and a rule saying formwork implies a slab
    would put an inference in a field reserved for observations. What a stage
    means, given that 6 of 9 images showed formwork, is the reader's call.
    """

    images: int = 0
    formwork_images: int = 0
    scaffolding_images: int = 0
    storeys_max: Optional[int] = None
    work_activity: Dict[str, int] = field(default_factory=dict)
    equipment: Dict[str, int] = field(default_factory=dict)
    materials: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "images": self.images,
            "formwork_images": self.formwork_images,
            "scaffolding_images": self.scaffolding_images,
            "storeys_max": self.storeys_max,
            "work_activity": dict(self.work_activity),
            "equipment": dict(self.equipment),
            "materials": dict(self.materials),
        }


def _indicators(observations: Sequence[StageObservation]) -> Indicators:
    """Tally the corroborating fields over the observations that voted."""
    counted = [o for o in observations if o.counted]
    activity: Counter = Counter()
    equipment: Counter = Counter()
    materials: Counter = Counter()
    storeys: List[int] = []
    for observation in counted:
        if observation.work_activity:
            activity[observation.work_activity] += 1
        for item in observation.equipment:
            equipment[item] += 1
        for item in observation.materials:
            materials[item] += 1
        if observation.storeys_visible:
            storeys.append(observation.storeys_visible)
    return Indicators(
        images=len(counted),
        formwork_images=sum(1 for o in counted if o.formwork_present),
        scaffolding_images=sum(1 for o in counted if o.scaffolding_present),
        storeys_max=max(storeys) if storeys else None,
        # Commonest first, then alphabetical, so the same tally always renders
        # in the same order.
        work_activity=dict(sorted(activity.items(), key=lambda kv: (-kv[1], kv[0]))),
        equipment=dict(sorted(equipment.items(), key=lambda kv: (-kv[1], kv[0]))),
        materials=dict(sorted(materials.items(), key=lambda kv: (-kv[1], kv[0]))),
    )


# --- building the observations -------------------------------------------------


def _bool(value: Any) -> Optional[bool]:
    """A stored flag as a bool, keeping None for "never answered".

    `app/core/scene_record.normalise` already does this on the way out of the
    table, so the value arriving here is a bool or None. Anything else is a
    record built by hand in a test, and the string forms are accepted for it.
    """
    if isinstance(value, bool) or value is None:
        return value
    word = str(value).strip().lower()
    if not word:
        return None
    return word in ("true", "1", "yes")


def _list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if not value:
        return []
    # A raw cell rather than a normalised record: `scene_record.LIST_SEPARATOR`.
    return [part.strip() for part in str(value).split(";") if part.strip()]


def observations_for(
    visits: Sequence[VisitDetail],
    scenes: Dict[str, Dict[str, Any]],
    image_ids: Dict[str, str],
) -> List[StageObservation]:
    """Turn visits plus their scene records into weighted observations.

    `image_ids` maps a link to the image it was ingested as
    (`UrlRecordStore.image_ids_for_urls`) and `scenes` maps that image to its
    answers (`SceneRecordStore.get_many`). A link absent from either is an
    observation with weight 0 and `no_scene_record`: the visit happened and the
    photograph exists, it simply has not been read yet, and reporting it as
    missing is what tells a caller that ingesting the rest would change the
    answer.

    **One photograph counts once.** The same link can be filed against several
    visits, and the same picture can reach the corpus by several links -- both
    resolve to one `image_id`, and the earliest visit day keeps it. A photograph
    submitted twice is one observation of the building; counting it twice would
    let a duplicated selfie outvote genuine evidence. The later copies come back
    as `duplicate_image`, which is also exactly the signal the rest of this
    service exists to raise.
    """
    ordered = sorted(
        visits,
        key=lambda v: (
            _as_day(v.visit_date) or _as_day(v.entry_timestamp) or "9999-12-31",
            str(v.entry_timestamp or ""),
            v.dh_id if v.dh_id is not None else 0,
            v.source_url,
        ),
    )

    observations: List[StageObservation] = []
    first_seen: Dict[str, str] = {}
    for visit in ordered:
        link = (visit.source_url or "").strip()
        if not link:
            # A visit with no photograph is not an observation of the building.
            # It is still a visit, and `SiteCluster.visits` counts it.
            continue
        day = _as_day(visit.visit_date) or _as_day(visit.entry_timestamp)
        image_id = (image_ids.get(link) or "").strip()
        record = scenes.get(image_id) if image_id else None

        if not image_id or record is None:
            observations.append(
                StageObservation(
                    image_id=image_id,
                    source_url=link,
                    visit_day=day,
                    stage=None,
                    # Two different jobs, so two different reasons. No
                    # `image_id` means the link was never ingested. An
                    # `image_id` with no scene row means the image was
                    # ingested and its questionnaire was not recorded -- the
                    # money is already spent, and re-running the probe is what
                    # fills it in.
                    dropped="not_ingested" if not image_id else "no_scene_record",
                    selfie_status=visit.selfie_status,
                )
            )
            continue

        if image_id in first_seen:
            observations.append(
                StageObservation(
                    image_id=image_id,
                    source_url=link,
                    visit_day=day,
                    stage=record.get("construction_stage") or None,
                    dropped="duplicate_image",
                    selfie_status=visit.selfie_status,
                )
            )
            continue
        first_seen[image_id] = day or ""

        observations.append(_observe(visit, link, day, image_id, record))
    return observations


def _observe(
    visit: VisitDetail,
    link: str,
    day: Optional[str],
    image_id: str,
    record: Dict[str, Any],
) -> StageObservation:
    """One image's answers as a weighted observation.

    The order of the refusals is the order of authority. A reviewer's rejection
    outranks anything the model said about the picture, so it is tested first;
    only then does the questionnaire get a say, and `image_usable` -- the
    model's own "there is nothing here to judge" -- comes before its reading of
    a stage, because a stage read off an unusable image is not evidence.
    """
    stage = (record.get("construction_stage") or "").strip().lower() or None
    present = _bool(record.get("construction_present"))
    usable = _bool(record.get("image_usable"))
    observation = StageObservation(
        image_id=image_id,
        source_url=link,
        visit_day=day,
        stage=stage,
        construction_present=present,
        subject_confidence=(record.get("subject_confidence") or None),
        image_quality=(record.get("image_quality") or None),
        image_usable=usable,
        selfie_status=visit.selfie_status,
        formwork_present=_bool(record.get("formwork_present")),
        scaffolding_present=_bool(record.get("scaffolding_present")),
        storeys_visible=record.get("storeys_visible"),
        work_activity=(record.get("work_activity") or None),
        equipment=_list(record.get("equipment_present") or record.get("equipment")),
        materials=_list(record.get("materials_present") or record.get("materials")),
        footprint_band=(record.get("footprint_band") or None),
        storeys_planned=record.get("storeys_planned"),
        structural_system=(record.get("structural_system") or None),
    )

    if visit.selfie_rejected:
        observation.dropped = "selfie_rejected"
        return observation
    if usable is False:
        observation.dropped = "image_unusable"
        return observation
    if present is False:
        observation.dropped = "no_construction"
        return observation
    if stage and stage == _renovation_name():
        observation.dropped = "renovation"
        return observation
    if not is_ladder_stage(stage):
        observation.dropped = "stage_indeterminate"
        return observation

    confidence = CONFIDENCE_WEIGHT.get(observation.subject_confidence or "", 0.6)
    quality = QUALITY_WEIGHT.get(observation.image_quality or "", 0.85)
    observation.weight = confidence * quality
    return observation


# --- consolidating ------------------------------------------------------------


@dataclass
class StageReading:
    """The consolidated stage for one site, and everything behind it."""

    stage: Optional[str] = None
    label: str = ""
    confidence: float = 0.0
    stage_index: Optional[int] = None
    # A factory and not `STAGE_COUNT`: that constant is the seed, and a default
    # captured at import would keep saying seven after a stage was added.
    stage_count: int = field(default_factory=stage_count)
    completion_pct: Optional[float] = None
    completion_basis: str = "unconfigured"
    images_read: int = 0
    images_counted: int = 0
    votes: Dict[str, float] = field(default_factory=dict)
    dropped: Dict[str, int] = field(default_factory=dict)
    indicators: Indicators = field(default_factory=Indicators)
    recency_half_life_days: Optional[float] = None
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "label": self.label,
            "confidence": round(self.confidence, 4),
            "stage_index": self.stage_index,
            "stage_count": self.stage_count,
            "completion_pct": self.completion_pct,
            "completion_basis": self.completion_basis,
            "images_read": self.images_read,
            "images_counted": self.images_counted,
            "votes": {stage: round(weight, 6) for stage, weight in self.votes.items()},
            "dropped": dict(self.dropped),
            "indicators": self.indicators.to_dict(),
            "recency_half_life_days": self.recency_half_life_days,
            "message": self.message,
        }


def consolidate(
    observations: Sequence[StageObservation],
    half_life_days: Optional[float] = None,
) -> StageReading:
    """One stage for the whole set, weighted by trust and by recency.

    **Recency is measured from the newest observation in the set, not from
    today.** A building progresses, so a photograph from March is weaker
    evidence of what stands there now than one from August -- but a site last
    visited in March is not therefore unknown, it is a site last seen at that
    stage. Anchoring the decay to the newest photograph says the second thing;
    anchoring it to today's date would say the first about both and report every
    dormant site as low confidence for the sole reason that nobody has been.

    `half_life_days` of 0 or None turns the decay off and every counted image
    weighs the same.

    **Ties go to the later stage.** A site whose photographs show both walls and
    a slab being poured is at the slab: the walls are visible because they are
    still there, not because the work went back to them.

    `confidence` is the winning stage's share of all the weight cast -- 1.0 when
    every image agreed, 0.34 when three stages split it evenly. It is a measure
    of agreement between photographs and nothing more; it is not a probability
    that the building is at that stage.
    """
    reading = StageReading(recency_half_life_days=half_life_days or None)
    reading.images_read = len(observations)
    reading.dropped = {reason: 0 for reason in DROP_REASONS}
    for observation in observations:
        if observation.dropped in reading.dropped:
            reading.dropped[observation.dropped] += 1

    counted = [o for o in observations if o.counted]
    reading.images_counted = len(counted)
    reading.indicators = _indicators(observations)

    model = completion_model()
    reading.completion_basis = model.basis

    if not counted:
        reading.message = _nothing_counted(reading)
        return reading

    newest = max((o.visit_day or "" for o in counted), default="")
    newest_day = _day_number(newest)

    votes: Dict[str, float] = defaultdict(float)
    for observation in counted:
        weight = observation.weight
        if half_life_days and half_life_days > 0 and newest_day is not None:
            observed_day = _day_number(observation.visit_day)
            if observed_day is not None:
                age = max(0, newest_day - observed_day)
                weight *= 0.5 ** (age / float(half_life_days))
        votes[str(observation.stage)] += weight

    total = sum(votes.values())
    # Ladder order for the walk, so the tie-break is `later_stage` rather than
    # whichever key the dict happened to yield first.
    winner: Optional[str] = None
    best = 0.0
    rungs = ladder()
    for stage in rungs:
        weight = votes.get(stage, 0.0)
        if weight <= 0.0:
            continue
        if winner is None or weight > best:
            winner, best = stage, weight
        elif weight == best:
            winner = later_stage(winner, stage)
            best = votes.get(str(winner), best)

    reading.stage = winner
    reading.label = stage_label(winner)
    reading.stage_index = stage_index(winner)
    reading.confidence = (best / total) if total > 0 else 0.0
    reading.completion_pct = model.percent(winner)
    reading.votes = {
        stage: votes[stage] for stage in rungs if votes.get(stage, 0.0) > 0.0
    }
    reading.message = _reading_message(reading)
    return reading


def _nothing_counted(reading: StageReading) -> str:
    """Why a site has no stage, said in the terms of what was actually read."""
    if reading.images_read == 0:
        return "No photograph has been logged against this site in the window."
    parts = [f"{reading.images_read} photograph(s) read, none of which could vote"]
    reasons = [
        (count, reason.replace("_", " "))
        for reason, count in reading.dropped.items()
        if count
    ]
    if reasons:
        reasons.sort(key=lambda pair: (-pair[0], pair[1]))
        parts.append("; ".join(f"{count} {reason}" for count, reason in reasons))
    return ": ".join(parts) + "."


def _reading_message(reading: StageReading) -> str:
    body = (
        f"{reading.label} on {reading.images_counted} of {reading.images_read} "
        f"photograph(s), {reading.confidence * 100:.0f}% agreement"
    )
    if reading.completion_pct is None:
        body += "; no completion percentage is configured, so none is reported"
    else:
        body += f"; {reading.completion_pct:g}% complete by the configured stage model"
    return body + "."


# --- the timeline -------------------------------------------------------------


@dataclass
class TimelinePoint:
    """One day of a site's history, and the running best it had reached.

    `stage` is that day's own reading. `reached` is the furthest stage any day
    up to and including this one showed -- the monotonic curve, which is what a
    progress chart plots, because a building does not un-build itself.

    `regressed` is true when the day read *earlier* than `reached`. That is a
    fact worth surfacing and it is not a delay: the commonest causes are a
    photograph taken from a different corner of the site, and a photograph of
    something else entirely filed against the visit.
    """

    day: str
    stage: Optional[str]
    label: str = ""
    confidence: float = 0.0
    images_counted: int = 0
    images_read: int = 0
    stage_index: Optional[int] = None
    reached: Optional[str] = None
    reached_index: Optional[int] = None
    regressed: bool = False
    completion_pct: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day": self.day,
            "stage": self.stage,
            "label": self.label,
            "confidence": round(self.confidence, 4),
            "images_counted": self.images_counted,
            "images_read": self.images_read,
            "stage_index": self.stage_index,
            "reached": self.reached,
            "reached_index": self.reached_index,
            "regressed": self.regressed,
            "completion_pct": self.completion_pct,
        }


def timeline(observations: Sequence[StageObservation]) -> List[TimelinePoint]:
    """The site's stage day by day, oldest first, with the monotonic curve.

    Each day is consolidated on its own with the recency decay **off**: within
    one day there is no newer and older photograph, and applying a half-life
    inside a day would weight two pictures of the same morning differently for
    no reason.

    A day whose photographs all fell out still appears, with `stage: null` and
    the counts saying why. Dropping it would make a gap in the record look like
    a gap in the visits.
    """
    by_day: Dict[str, List[StageObservation]] = defaultdict(list)
    for observation in observations:
        if observation.visit_day:
            by_day[observation.visit_day].append(observation)

    points: List[TimelinePoint] = []
    reached: Optional[str] = None
    model = completion_model()
    for day in sorted(by_day):
        reading = consolidate(by_day[day], half_life_days=None)
        index = reading.stage_index
        previous = reached
        reached = later_stage(reached, reading.stage) if reading.stage else reached
        points.append(
            TimelinePoint(
                day=day,
                stage=reading.stage,
                label=reading.label,
                confidence=reading.confidence,
                images_counted=reading.images_counted,
                images_read=reading.images_read,
                stage_index=index,
                reached=reached,
                reached_index=stage_index(reached),
                # Compared against what had been reached *before* this day, so
                # the day that first reaches a stage is never its own
                # regression.
                regressed=bool(
                    index is not None
                    and previous is not None
                    and index < (stage_index(previous) or 0)
                ),
                completion_pct=model.percent(reading.stage),
            )
        )
    return points


def days_in_current_stage(points: Sequence[TimelinePoint]) -> Optional[int]:
    """Days between the first sighting of the current stage and the last visit.

    Measured against the last visit, not against today: this is "how long the
    site has been observed at this stage", which is a fact, and not "how overdue
    it is", which would need an expected duration nobody has supplied.

    None when no day carries a stage at all.
    """
    dated = [p for p in points if p.reached]
    if not dated:
        return None
    final = dated[-1].reached
    first = next((p.day for p in dated if p.reached == final), None)
    start, end = _day_number(first), _day_number(dated[-1].day)
    if start is None or end is None:
        return None
    return max(0, end - start)


# --- how big the project is, and which of four stages it is at ------------------
#
# Everything above this line places a site on `stage_model.LADDER`, the
# seven-rung sequence recorded on every image. Everything below answers the two
# questions a duration needs answered first: how big the project is, and which
# of four stages it has reached.
#
# Both stage readings are kept, side by side. The rung reading is what every
# existing `/progress` response means and it must go on meaning it; the
# four-stage reading is the coarser one, and it is what the forecast is asked
# about.


@dataclass
class SlotReading:
    """The four-stage reading for one site."""

    slot: Optional[str] = None
    label: str = ""
    confidence: float = 0.0
    index: Optional[int] = None
    count: int = 0
    fraction: Optional[float] = None
    works: str = ""
    next: Optional[str] = None
    remaining: List[str] = field(default_factory=list)
    images_counted: int = 0
    votes: Dict[str, float] = field(default_factory=dict)
    note: str = ""
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "slot": self.slot,
            "label": self.label,
            "confidence": round(self.confidence, 4),
            "index": self.index,
            "count": self.count,
            "fraction": self.fraction,
            "works": self.works,
            "next": self.next,
            "remaining": list(self.remaining),
            "images_counted": self.images_counted,
            "votes": {slot: round(weight, 6) for slot, weight in self.votes.items()},
            "note": self.note,
            "message": self.message,
        }


def scope_for(observations: Sequence[StageObservation]) -> "Scope":
    """How big this site's project is, from the photographs that voted.

    Uses the same weights the stage reading uses -- see
    `StageObservation.scope_reading` on why the two must not differ.
    """
    from app.core.scope_model import consolidate_scope

    return consolidate_scope([o.scope_reading() for o in observations if o.counted])


def consolidate_slots(
    observations: Sequence[StageObservation],
    scope: "Scope",
    half_life_days: Optional[float] = None,
) -> SlotReading:
    """One of four stages for the whole set.

    The same weighting, the same recency decay and the same tie-break as
    `consolidate` -- and deliberately not implemented by mapping that function's
    winning rung. Mapping every rung and then voting is a different operation
    from voting on rungs and then mapping the winner, and it is the correct one
    whenever two rungs share a stage.

    Measured on nine synthetic photographs of one RCC frame, five reading
    `structural_frame` and four reading `slab_cast`: rung-first reports
    `structural_frame` at 0.56 agreement, because it sees a 5-4 split. Slot-first
    reports `structure` at 1.00, because under a frame both rungs ARE the
    structural work -- the slab is cast with the skeleton it sits on -- and the
    nine photographs agree completely about what the building is doing. The 0.56
    is an artefact of asking at the wrong resolution, and a reading carrying it
    would look contested when nothing was in dispute.

    `scope` is read only for its `structural_system`, which decides whether
    casting the slab is holding the building up or closing it in. The SIZE
    plays no part in reading a stage -- it is what the forecast multiplies by
    afterwards.
    """
    from app.core.scope_model import SLOTS, later_slot, slot_for_rung, slot_position

    reading = SlotReading(count=len(SLOTS))
    counted = [o for o in observations if o.counted]
    reading.images_counted = len(counted)

    if not counted:
        reading.note = "No photograph of this site could vote on a stage."
        reading.message = reading.note
        return reading

    newest_day = _day_number(max((o.visit_day or "" for o in counted), default=""))

    votes: Dict[str, float] = defaultdict(float)
    for observation in counted:
        slot = slot_for_rung(observation.stage, scope.structural_system)
        if not slot:
            continue
        weight = observation.weight
        if half_life_days and half_life_days > 0 and newest_day is not None:
            observed_day = _day_number(observation.visit_day)
            if observed_day is not None:
                weight *= 0.5 ** (max(0, newest_day - observed_day) / float(half_life_days))
        votes[slot] += weight

    if not votes:
        reading.note = (
            "No photograph's stage has a position among the four -- every one was "
            "renovation, indeterminate, or nothing being built."
        )
        reading.message = reading.note
        return reading

    total = sum(votes.values())
    # Walked in stage order so a tie resolves by `later_slot` rather than by
    # whichever key the dict yielded first.
    winner: Optional[str] = None
    best = 0.0
    for slot in SLOTS:
        weight = votes.get(slot, 0.0)
        if weight <= 0.0:
            continue
        if winner is None or weight > best:
            winner, best = slot, weight
        elif weight == best:
            winner = later_slot(winner, slot)
            best = votes.get(str(winner), best)

    position = slot_position(winner, scope.structural_system)
    reading.slot = position.slot
    reading.label = position.label
    reading.index = position.index
    reading.fraction = position.fraction
    reading.works = position.works
    reading.next = position.next
    reading.remaining = list(position.remaining)
    reading.note = position.note
    reading.confidence = (best / total) if total > 0 else 0.0
    reading.votes = {slot: votes[slot] for slot in SLOTS if votes.get(slot, 0.0) > 0.0}
    reading.message = _slot_message(reading, scope)
    return reading


def _slot_message(reading: SlotReading, scope: "Scope") -> str:
    size = scope.size if scope.size != "indeterminate" else "unsized"
    body = (
        f"{reading.label} ({(reading.index or 0) + 1} of {reading.count}) on a {size} "
        f"project, from {reading.images_counted} photograph(s) with "
        f"{reading.confidence * 100:.0f}% agreement"
    )
    if reading.works:
        body += f". The work at this stage is {reading.works}"
    if reading.remaining:
        body += f". Still to come: {', '.join(reading.remaining)}"
    return body + "."


@dataclass
class SlotPoint:
    """One day of a site's history on the four-stage ladder."""

    day: str
    slot: Optional[str]
    label: str = ""
    index: Optional[int] = None
    reached: Optional[str] = None
    reached_index: Optional[int] = None
    images_counted: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day": self.day,
            "slot": self.slot,
            "label": self.label,
            "index": self.index,
            "reached": self.reached,
            "reached_index": self.reached_index,
            "images_counted": self.images_counted,
        }


def slot_timeline(
    observations: Sequence[StageObservation],
    scope: "Scope",
) -> List[SlotPoint]:
    """The site's slot day by day, oldest first, with the monotonic curve.

    As `timeline`, and consolidated per day with the decay off for the same
    reason: within one day there is no newer photograph.
    """
    from app.core.scope_model import later_slot, slot_index, slot_label

    by_day: Dict[str, List[StageObservation]] = defaultdict(list)
    for observation in observations:
        if observation.visit_day:
            by_day[observation.visit_day].append(observation)

    points: List[SlotPoint] = []
    reached: Optional[str] = None
    for day in sorted(by_day):
        reading = consolidate_slots(by_day[day], scope, half_life_days=None)
        reached = later_slot(reached, reading.slot) if reading.slot else reached
        points.append(
            SlotPoint(
                day=day,
                slot=reading.slot,
                label=slot_label(reading.slot),
                index=reading.index,
                reached=reached,
                reached_index=slot_index(reached),
                images_counted=reading.images_counted,
            )
        )
    return points


def days_in_current_slot(points: Sequence[SlotPoint]) -> Optional[int]:
    """Days between the first sighting of the current slot and the last visit.

    Measured against the last visit and not against today, for the reason
    `days_in_current_stage` gives: this is how long the site has been *observed*
    at this stage, which is a fact, and not how overdue it is, which is the
    question `app/core/site_forecast.py` is for.
    """
    dated = [p for p in points if p.reached]
    if not dated:
        return None
    final = dated[-1].reached
    first = next((p.day for p in dated if p.reached == final), None)
    start, end = _day_number(first), _day_number(dated[-1].day)
    if start is None or end is None:
        return None
    return max(0, end - start)


def observed_slot_days(points: Sequence[SlotPoint]) -> Dict[str, int]:
    """How long this site actually spent in each slot it was seen to leave.

    The arithmetic counterweight to the forecast. Only slots the site was
    witnessed both entering and leaving are counted -- the current slot is still
    running and its elapsed time is not a duration -- so this is usually short or
    empty, and empty is the honest answer for a site photographed twice.

    It is measured between first sightings, which makes every figure a lower
    bound on the real duration: the work started some time before the first
    photograph that showed it and ended some time before the first photograph
    that showed the next stage. Stated rather than corrected, because the visit
    schedule is not ours to model.
    """
    spans: Dict[str, int] = {}
    first_seen: Dict[str, str] = {}
    for point in points:
        if point.reached and point.reached not in first_seen:
            first_seen[point.reached] = point.day
    ordered = list(first_seen.items())
    for (slot, entered), (_, next_entered) in zip(ordered, ordered[1:]):
        start, end = _day_number(entered), _day_number(next_entered)
        if start is not None and end is not None and end >= start:
            spans[slot] = end - start
    return spans


# --- clustering visits into sites ---------------------------------------------


@dataclass
class SiteCluster:
    """One account's visits at one place, and the reading over them."""

    site_id: str
    dealer_id: str
    index: int
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    radius_m: float = 0.0
    visits: int = 0
    visits_with_photo: int = 0
    first_visit: Optional[str] = None
    last_visit: Optional[str] = None
    declared_running_sites: Optional[int] = None
    details: List[VisitDetail] = field(default_factory=list)
    observations: List[StageObservation] = field(default_factory=list)
    reading: StageReading = field(default_factory=StageReading)
    points: List[TimelinePoint] = field(default_factory=list)
    days_in_stage: Optional[int] = None
    # The scope-first reading, alongside the rung reading above rather than
    # instead of it. See the section header above `SlotReading`.
    scope: Optional[Any] = None
    slot_reading: SlotReading = field(default_factory=SlotReading)
    slot_points: List[SlotPoint] = field(default_factory=list)
    days_in_slot: Optional[int] = None
    slot_days_observed: Dict[str, int] = field(default_factory=dict)

    @property
    def located(self) -> bool:
        return self.latitude is not None and self.longitude is not None


def cluster_visits(
    visits: Sequence[VisitDetail],
    radius_m: float,
    max_visits: int = 0,
) -> Tuple[List[List[VisitDetail]], List[VisitDetail], bool]:
    """Split one account's visits into places, as (clusters, unlocated, truncated).

    Single-linkage: two visits join if they are within `radius_m` of each other,
    and a chain of such pairs is one site. That is the right shape for a
    building -- photographs are taken from the gate, from the road and from
    inside, tens of metres apart, and a centroid rule would split one house in
    two the first time someone stood across the street.

    The cost is chaining: a row of houses each 100 m apart merges into one
    cluster at a 150 m radius. That is a real limitation of having no site
    identifier to read, and it is reported rather than hidden -- `radius_m` on
    the answer is the widest distance from the centre to any member, so a
    cluster that has chained across a village says so by coming back 800 m wide.

    O(n^2) in the number of located visits, which is why `max_visits` bounds it:
    the busiest account in the corpus has 628 visits since `DB_MIN_DATE` (about
    197,000 distance calculations, a few milliseconds), but the bound is what
    stops a pathological account from becoming a slow request. When it bites,
    the *most recent* visits are kept -- a progress reading is about the current
    state -- and the third return value is True so the caller can say so.

    Visits with no usable fix come back separately. They are real visits and
    their photographs are real evidence about the account; they simply cannot be
    placed, so they cannot be assigned to one of several sites.
    """
    located = [v for v in visits if v.has_fix]
    unlocated = [v for v in visits if not v.has_fix]

    truncated = False
    if max_visits and len(located) > int(max_visits):
        located = sorted(
            located,
            key=lambda v: (
                _as_day(v.entry_timestamp) or _as_day(v.visit_date) or "",
                str(v.entry_timestamp or ""),
                v.dh_id if v.dh_id is not None else 0,
            ),
            reverse=True,
        )[: int(max_visits)]
        truncated = True

    # Sorted before the union-find so the same visits always produce the same
    # clusters in the same order, whatever order MySQL returned the rows in.
    located = sorted(
        located,
        key=lambda v: (
            _as_day(v.visit_date) or _as_day(v.entry_timestamp) or "",
            str(v.entry_timestamp or ""),
            v.dh_id if v.dh_id is not None else 0,
            v.source_url,
        ),
    )

    parent = list(range(len(located)))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[max(a, b)] = min(a, b)

    limit = float(radius_m)
    for i in range(len(located)):
        for j in range(i + 1, len(located)):
            if find(i) == find(j):
                continue
            gap = haversine_m(
                float(located[i].latitude), float(located[i].longitude),
                float(located[j].latitude), float(located[j].longitude),
            )
            if gap <= limit:
                union(i, j)

    groups: Dict[int, List[VisitDetail]] = defaultdict(list)
    for position, visit in enumerate(located):
        groups[find(position)].append(visit)

    # Biggest cluster first, then oldest, then by position: a stable order that
    # puts the account's main site at index 1.
    ordered = sorted(
        groups.values(),
        key=lambda group: (
            -len(group),
            min((_as_day(v.visit_date) or "9999-12-31") for v in group),
            min((float(v.latitude) for v in group)),
        ),
    )
    return ordered, unlocated, truncated


def _spread(centre: Optional[Tuple[float, float]], group: Sequence[VisitDetail]) -> float:
    """The widest distance from a cluster's centre to any of its members."""
    if centre is None:
        return 0.0
    latitude, longitude = centre
    return max(
        (
            haversine_m(latitude, longitude, float(v.latitude), float(v.longitude))
            for v in group
            if v.has_fix
        ),
        default=0.0,
    )


def _read_cluster(
    cluster: SiteCluster,
    visits: Sequence[VisitDetail],
    scenes: Dict[str, Dict[str, Any]],
    image_ids: Dict[str, str],
    half_life: Optional[float],
) -> None:
    """Both readings for one cluster, in the order they depend on each other.

    Scope first, then the slot reading resolved against it -- which is the whole
    ordering this feature exists to get right. The rung reading does not depend
    on the scope and is computed alongside, unchanged.
    """
    _describe(cluster)
    cluster.observations = observations_for(visits, scenes, image_ids)

    cluster.reading = consolidate(cluster.observations, half_life_days=half_life)
    cluster.points = timeline(cluster.observations)
    cluster.days_in_stage = days_in_current_stage(cluster.points)

    cluster.scope = scope_for(cluster.observations)
    cluster.slot_reading = consolidate_slots(
        cluster.observations, cluster.scope, half_life_days=half_life
    )
    cluster.slot_points = slot_timeline(cluster.observations, cluster.scope)
    cluster.days_in_slot = days_in_current_slot(cluster.slot_points)
    cluster.slot_days_observed = observed_slot_days(cluster.slot_points)


def _describe(cluster: SiteCluster) -> None:
    """Fill in one cluster's dates, counts and declared site count."""
    days = sorted(
        day for day in (_as_day(v.visit_date) or _as_day(v.entry_timestamp) for v in cluster.details)
        if day
    )
    cluster.visits = len(cluster.details)
    cluster.visits_with_photo = sum(1 for v in cluster.details if (v.source_url or "").strip())
    cluster.first_visit = days[0] if days else None
    cluster.last_visit = days[-1] if days else None
    # The most recent visit that answered the question wins. It is a declared
    # figure that changes over time -- an account with two sites in June can
    # have four in August -- so the latest answer is the current one, and an
    # older visit's answer is not averaged into it.
    for visit in sorted(
        cluster.details,
        key=lambda v: (_as_day(v.visit_date) or "", str(v.entry_timestamp or "")),
        reverse=True,
    ):
        declared = visit.declared_running_sites
        if declared is not None:
            cluster.declared_running_sites = declared
            break


# --- the whole account --------------------------------------------------------


@dataclass
class DealerProgress:
    """Every site of one account, with the reading and timeline for each."""

    dealer_id: str
    profile: Optional[Any] = None
    sites: List[SiteCluster] = field(default_factory=list)
    unlocated: Optional[SiteCluster] = None
    visits_read: int = 0
    images_read: int = 0
    cluster_radius_m: float = 0.0
    truncated: bool = False
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    timings_ms: Dict[str, float] = field(default_factory=dict)
    message: str = ""


def read_dealer(
    dealer_id: str,
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    cluster_radius_m: Optional[float] = None,
    half_life_days: Optional[float] = None,
    max_visits: Optional[int] = None,
    visit_db=None,
    url_store=None,
    scene_store=None,
) -> DealerProgress:
    """One account's sites, consolidated. The orchestrator for everything above.

    Four reads, and only the first leaves this machine:

      1. `dealerhistory` for the account's visits -- an indexed lookup on
         `dealer_id`, plus the `DB_MIN_DATE` floor.
      2. `dealer_master` for the account's type and registered position -- a
         primary-key lookup.
      3. `image_urls` locally, to turn each link into the image it was ingested
         as.
      4. `image_scenes` locally, for the answers.

    Nothing is embedded and nothing is sent to Gemini, so this call costs two
    MySQL lookups and two local queries however many times it is made.
    """
    from app.config import get_settings

    settings = get_settings()
    number = str(dealer_id or "").strip()
    if not number:
        raise SiteProgressError("Supply a dealer number")

    radius = float(
        cluster_radius_m if cluster_radius_m is not None
        else getattr(settings, "site_cluster_radius_m", 150.0)
    )
    half_life = (
        half_life_days if half_life_days is not None
        else getattr(settings, "site_recency_half_life_days", 30.0)
    )
    cap = int(
        max_visits if max_visits is not None
        else getattr(settings, "site_cluster_max_visits", 2000)
    )

    if visit_db is None:
        from app.core.visit_db import get_visit_db

        visit_db = get_visit_db()
    if url_store is None:
        from app.core.url_record import get_url_record_store

        url_store = get_url_record_store()
    if scene_store is None:
        from app.core.scene_record import get_scene_record_store

        scene_store = get_scene_record_store()

    report = DealerProgress(
        dealer_id=number,
        cluster_radius_m=radius,
        date_from=date_from,
        date_to=date_to,
    )

    started = time.perf_counter()
    visits = visit_db.site_visits(number, date_from=date_from, date_to=date_to)
    report.timings_ms["visits"] = _ms(started)
    report.visits_read = len(visits)

    started = time.perf_counter()
    try:
        profiles = visit_db.dealer_profiles([number])
        report.profile = profiles.get(number)
    except Exception as exc:
        # The profile is context, not the answer. An account missing from
        # `dealer_master`, or a join that failed, must not cost the reading.
        logger.warning("Could not read dealer_master for %s: %s", number, exc)
    report.timings_ms["profile"] = _ms(started)

    started = time.perf_counter()
    links = sorted({(v.source_url or "").strip() for v in visits if (v.source_url or "").strip()})
    image_ids = url_store.image_ids_for_urls(links) if links else {}
    scenes = scene_store.get_many(set(image_ids.values())) if image_ids else {}
    report.timings_ms["records"] = _ms(started)
    report.images_read = len(scenes)

    groups, unlocated, truncated = cluster_visits(visits, radius, cap)
    report.truncated = truncated

    for position, group in enumerate(groups, start=1):
        centre = median_fix(group)
        cluster = SiteCluster(
            site_id=f"{number}-{position}",
            dealer_id=number,
            index=position,
            latitude=centre[0] if centre else None,
            longitude=centre[1] if centre else None,
            radius_m=round(_spread(centre, group), 1),
            details=list(group),
        )
        _read_cluster(cluster, group, scenes, image_ids, half_life)
        report.sites.append(cluster)

    if unlocated:
        # One bucket, not a site: these visits have no position, so they cannot
        # be said to be at the same place as each other either. The reading over
        # them is still worth having -- it is what the account's photographs say
        # when the handset had no fix -- and it is kept out of every located
        # site's numbers.
        cluster = SiteCluster(
            site_id=f"{number}-unlocated",
            dealer_id=number,
            index=0,
            details=list(unlocated),
        )
        _read_cluster(cluster, unlocated, scenes, image_ids, half_life)
        report.unlocated = cluster

    report.message = _dealer_message(report)
    return report


def _dealer_message(report: DealerProgress) -> str:
    if not report.visits_read:
        return (
            f"No visit is logged against dealer {report.dealer_id} in this window "
            f"at or after the service's date floor."
        )
    parts = [
        f"{report.visits_read} visit(s), {len(report.sites)} site(s) within "
        f"{report.cluster_radius_m:g} m of each other"
    ]
    if report.unlocated:
        parts.append(f"{report.unlocated.visits} visit(s) with no GPS fix")
    every = [*report.sites, report.unlocated] if report.unlocated else list(report.sites)
    absent = sum(site.reading.dropped.get("not_ingested", 0) for site in every)
    if absent:
        parts.append(f"{absent} photograph(s) not yet ingested, so not read")
    # Worth saying separately: this one is already paid for. The vector exists
    # and only the questionnaire is missing, so the answer would change without
    # another download or another embedding.
    unrecorded = sum(site.reading.dropped.get("no_scene_record", 0) for site in every)
    if unrecorded:
        parts.append(
            f"{unrecorded} already embedded but carrying no scene record, so not read either"
        )
    if report.truncated:
        parts.append("the visit list was capped, so only the most recent were placed")
    return "; ".join(parts) + "."


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 3)


# --- the corpus in aggregate --------------------------------------------------
#
# `read_dealer` above answers "what is this site at", one account at a time, and
# each call is a lookup into somebody else's production MySQL. The dashboard
# question -- "what does the whole corpus look like" -- must not be that call run
# 450,000 times. It is answered here instead, from `image_scenes` alone: no
# dealer, no visit table, no site clustering, one local GROUP BY.
#
# The trade is real and worth stating: this counts *images*, not sites. An
# account photographed forty times contributes forty rows. It is the right shape
# for "how much of what we photograph is at the frame stage" and the wrong shape
# for "how many sites are at the frame stage", and the response says which it is.

# Same expression, and the same reason, as app/core/brand_rollup._MONTH.
_MONTH = "SUBSTR(CAST(created_at AS TEXT), 1, 7)"


def stage_summary(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    db=None,
) -> Dict[str, Any]:
    """The stage mix across every image the corpus holds, and by month.

    One query, aggregated in the database. Three counts are kept apart because
    collapsing them is the mistake that makes a corpus of shopfronts look like a
    corpus of building sites:

      `images`            every scene record in the window
      `construction`      those where `construction_present` is true
      `on_ladder`         those whose stage has a position in the sequence of
                          works -- which is the only denominator a stage share
                          means anything against

    Measured on the 2,009 rows held today: 997 have no stage at all, 1,005 are on
    the ladder and 7 are `indeterminate`. A stage mix quoted against 2,009 would
    halve every share.
    """
    from app.config import get_settings

    if db is None:
        from app.core.record_db import get_record_db

        db = get_record_db()

    clauses: List[str] = []
    params: List[Any] = []
    if date_from:
        clauses.append("CAST(created_at AS TEXT) >= %s")
        params.append(f"{str(date_from).strip()[:10]} 00:00:00")
    if date_to:
        clauses.append("CAST(created_at AS TEXT) <= %s")
        params.append(f"{str(date_to).strip()[:10]} 23:59:59")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    from app.core.scene_record import TABLE as SCENE_TABLE

    rows = db.select(
        f"SELECT {_MONTH} AS month, construction_stage, construction_present, "
        f"COUNT(*) AS images FROM {SCENE_TABLE} {where} "
        f"GROUP BY {_MONTH}, construction_stage, construction_present",
        params,
    )

    model = completion_model()
    images = construction = on_ladder = indeterminate = renovation = 0
    rungs = ladder()
    renovation_name = _renovation_name()
    fallback_name = _fallback_name()
    per_stage: Dict[str, int] = {stage: 0 for stage in rungs}
    months: Dict[str, Dict[str, Any]] = {}

    for row in rows:
        count = int(row.get("images") or 0)
        if count <= 0:
            continue
        month = (row.get("month") or "")[:7] or "unknown"
        stage = (row.get("construction_stage") or "").strip().lower() or None
        present = _bool(row.get("construction_present"))

        images += count
        if present:
            construction += count
        if stage and stage == renovation_name:
            renovation += count
        elif stage and stage == fallback_name:
            indeterminate += count
        elif is_ladder_stage(stage):
            on_ladder += count
            per_stage[str(stage)] += count

        bucket = months.setdefault(
            month, {"month": month, "images": 0, "construction": 0, "on_ladder": 0, "stages": {}}
        )
        bucket["images"] += count
        if present:
            bucket["construction"] += count
        if is_ladder_stage(stage):
            bucket["on_ladder"] += count
            bucket["stages"][str(stage)] = bucket["stages"].get(str(stage), 0) + count

    return {
        "images": images,
        "construction_images": construction,
        "on_ladder_images": on_ladder,
        "indeterminate_images": indeterminate,
        "renovation_images": renovation,
        "counts": "images",
        "stages": [
            {
                "stage": stage,
                "label": stage_label(stage),
                "index": position,
                "images": per_stage[stage],
                # Against the images that carry a ladder stage, which is the
                # only honest denominator -- see the docstring.
                "share": round(per_stage[stage] / on_ladder, 6) if on_ladder else 0.0,
                "completion_pct": model.percent(stage),
            }
            for position, stage in enumerate(rungs)
        ],
        "by_month": [months[month] for month in sorted(months)],
        "completion_basis": model.basis,
        "completion_configured": model.configured,
        "date_from": date_from,
        "date_to": date_to,
    }
