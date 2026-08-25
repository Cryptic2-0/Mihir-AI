"""The half of a verdict that was already bought, read back instead of re-asked.

`app/core/verdict_model.py` declares twenty-four answers. Six of them are
judgements over more than one photograph and a model decides those. **The other
eighteen are properties of one image, and every one of them is already sitting in
`image_scenes`**, written by the fifty-five-field questionnaire at ingest and paid
for once:

    verdict field          what already answers it
    stage                  construction_stage
    site_activity          work_activity
    workers_visible        people_count
    ppe                    ppe_observed
    quality_left / _right  image_quality, image_usable
    structural_observations steel_form, materials_present
    indicators             equipment_present, materials_present

Layer three used to pay a model to derive all of that a second time, per pair, up
to fifteen times per upload, from photographs it re-uploaded thirty times. Output
tokens bill at 8.3x input, so re-deriving observations was not a rounding error on
the bill -- it *was* the bill.

**Everything here is arithmetic over stored values.** No I/O, no model, no spend.
`progress` -- has this site moved on since the earlier photographs of it -- looks
like the one real judgement in the list and is not: both photographs carry a stage
and a date, `stage_model.LADDER` puts the stages in the order the work happens,
and comparing two positions on a ladder is subtraction.

**THE VERDICT IS ABOUT THE UPLOAD. The reference is not on trial.** Every
observation field here -- the quality, the stage, the activity, the workforce, the
protective equipment, the safety reading, the structure -- is read off the
**upload alone**. The reference photograph is evidence about the upload and
nothing else, and it contributes to exactly two answers: `progress`, which needs
an earlier picture of the site by definition, and the pair verdict the model
reaches. A reference is very often months old, filed by another field user,
against a different visit, and folding its blur or its bare heads into this row
would put the wrong visit on somebody's worklist -- a flag raised by a photograph
nobody is being asked about. `quality_right` is filled and stored because the
column exists, but `FLAG_RULES` reads only `quality_left`, and that asymmetry is
the whole point.

**Three rules hold everywhere, and they are the reason these fields were worded
the way they were.** A field the scene row does not carry derives
`indeterminate`, never a positive finding -- absence of an answer is not an
answer. `no_earlier_photograph` is not `no_change`: nothing to compare against is
a different state from compared-and-unchanged, and only the second is a finding.
And `floor_level` stays null unless the evidence genuinely reaches a level; see
`_floor_level` for why counted storeys never do.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.core.stage_model import is_ladder_stage, stage_index, stage_label

__all__ = [
    "DERIVED_FIELDS",
    "derive",
    "derive_quality",
    "derive_progress",
]


# What `derive` answers. Named here rather than inferred, so `verdict_model` can
# assert the two halves add up to the whole questionnaire and a field added to
# one and forgotten in the other is a failed import rather than a silent null.
DERIVED_FIELDS: Tuple[str, ...] = (
    "quality_left",
    "quality_right",
    "quality_note",
    "same_site",
    "stage",
    "stage_basis",
    "stage_confidence",
    "indicators",
    "progress",
    "progress_note",
    "floor_level",
    "floor_level_note",
    "structural_observations",
    "safety_compliance",
    "ppe",
    "ppe_note",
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


# --- the stage ------------------------------------------------------------------

_CONFIDENCE = {"high": 0.8, "medium": 0.5, "low": 0.25}


def _stage_of(fields: Optional[Dict[str, Any]]) -> Optional[str]:
    """One side's stage, or None when the side says nothing about building work."""
    if not fields:
        return None
    if fields.get("construction_present") is False:
        return "not_a_construction_site"
    stage = _text(fields.get("construction_stage"))
    return stage or None


def _stage_confidence(upload: Optional[Dict[str, Any]], agreed: bool) -> float:
    """How sure the upload's stage is, from its own `subject_confidence`.

    Not the same question `subject_confidence` answers -- that is confidence in
    *what the photograph is of* -- so the ceiling here is 0.8 and not 1.0: a
    stage inherited from a subject reading is at best as good as that reading and
    is never better.

    `agreed` false halves it: the reference read a different stage, and a number
    that stayed high while the evidence disagreed with itself would be reporting
    corroboration that is not there. That is the reference doing the one thing it
    is for -- informing the reading, never being read instead.
    """
    if not upload:
        return 0.0
    best = _CONFIDENCE.get(_text(upload.get("subject_confidence")), 0.0)
    return round(best if agreed else best / 2.0, 2)


_EQUIPMENT_PHRASES = {
    "mixer": "concrete mixer on site",
    "crane": "crane on site",
    "excavator_jcb": "excavator on site",
    "ladder": "ladder in use",
    "generator": "generator on site",
    "hand_tools": "hand tools in use",
}

_MATERIAL_PHRASES = {
    "tmt_bars_rods": "TMT bars on site",
    "steel_sections": "steel sections on site",
    "steel_coils": "steel coils on site",
    "wire_mesh": "wire mesh on site",
    "roofing_sheets": "roofing sheets on site",
    "cement_bags": "cement bags on site",
    "bricks": "bricks on site",
    "blocks": "blocks on site",
    "sand": "sand on site",
    "aggregate_gravel": "aggregate on site",
    "tiles": "tiles on site",
    "pipes": "pipes on site",
    "timber": "timber on site",
    "paint": "paint on site",
    "hardware": "hardware on site",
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


def _indicators(upload: Optional[Dict[str, Any]]) -> List[str]:
    """What the upload's stage rests on, as short phrases. Only what it read.

    The upload's own questionnaire and no other. An indicator lifted off a
    reference would be a reviewer told "the stage rests on scaffolding standing"
    about a photograph with no scaffolding in it.

    Empty is the ordinary outcome for a photograph of a shopfront, and it means
    the questionnaire recorded nothing visible to hang a stage on -- not that
    somebody looked and found the site bare.
    """
    if not upload:
        return []
    found: List[str] = []
    if upload.get("scaffolding_present") is True:
        found.append("scaffolding standing")
    if upload.get("formwork_present") is True:
        found.append("formwork or shuttering in place")
    for value in _list(upload.get("equipment_present")):
        phrase = _EQUIPMENT_PHRASES.get(value)
        if phrase:
            found.append(phrase)
    for value in _list(upload.get("materials_present")):
        phrase = _MATERIAL_PHRASES.get(value)
        if phrase:
            found.append(phrase)
    storeys = _int(upload.get("storeys_visible"))
    if storeys:
        found.append(f"{storeys} storey{'s' if storeys != 1 else ''} standing")
    return _unique(found)[:8]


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


# --- has it moved on ------------------------------------------------------------


def derive_progress(
    left: Optional[Dict[str, Any]],
    right: Optional[Dict[str, Any]],
    left_date: Optional[str] = None,
    right_date: Optional[str] = None,
) -> Tuple[str, str]:
    """Whether the site moved on, and the sentence a reviewer can check.

    Subtraction over `stage_model.LADDER`, which orders the stages in the order
    the work happens. What makes it arithmetic rather than judgement is that both
    inputs were already decided: each side's stage came off its questionnaire and
    each side's date off its visit row.

    **It is not a delay finding and must never be read as one.** There is no
    expected duration for any stage anywhere in this service -- `stage_model`
    refuses to invent one -- so `no_change` means the building looks the same as
    it did, and what that means about the project is the reader's call.
    """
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
    older_stage, newer_stage = _stage_of(older), _stage_of(newer)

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

    step = stage_index(newer_stage) - stage_index(older_stage)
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


# --- the floor level ------------------------------------------------------------


def _floor_level(upload: Optional[Dict[str, Any]]) -> Tuple[Optional[int], str]:
    """Always null, and the note says why. This is deliberate.

    The questionnaire counts `storeys_visible` -- how tall the building is -- and
    a building of visible height is not a floor number. Reading a level off it
    would mean assuming the work is at the top, which is an inference to fill a
    field and is exactly what the standing rule forbids. Zero is the ground
    floor and has a name, so a wrong zero here would file every roadside
    photograph on the ground floor rather than reading as "cannot tell".

    The count in the note is the **upload's**. A storey count off a reference is
    a fact about a different photograph, and printing it here would answer "how
    tall is this building" with somebody else's building.
    """
    storeys = _int(upload.get("storeys_visible")) if upload else None
    if storeys:
        return None, (
            f"No floor level is given. {storeys} storey{'s are' if storeys != 1 else ' is'} "
            f"visible, which is the building's height and not the level the work is at."
        )
    return None, (
        "No floor level is given: nothing on file counts storeys, and no level can be read "
        "from a photograph taken at street level."
    )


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


def _ppe(upload: Optional[Dict[str, Any]]) -> Tuple[str, Optional[str]]:
    """Whether the people at work **in the upload** are wearing protective kit.

    One of the four reasons a row reaches a worklist, so this is the field where
    reading the reference does the most damage: a helmetless crew photographed
    three months ago, by another field user, at another visit, would put *this*
    visit in front of a reviewer for a gap that is not in its picture.

    Read only when somebody is actually working: `nobody_at_work` is not a gap in
    practice and must not be flagged as one. `ppe_observed` empty is a definite
    negative and not a silence -- the questionnaire's note is "empty list when
    nobody is wearing any" -- which is what lets `not_worn` be a finding rather
    than a guess.
    """
    if not upload:
        return "indeterminate", None
    working = (
        _text(upload.get("people_activity")) == "working"
        and (_int(upload.get("people_count")) or 0) > 0
    )
    if not working:
        return "nobody_at_work", None

    worn = _list(upload.get("ppe_observed"))
    if not worn:
        return "not_worn", (
            "Work is under way and the questionnaire recorded no protective equipment on "
            "anybody in this photograph."
        )
    kit = _unique(item.replace("_", " ") for item in worn)
    return "worn", f"Protective equipment is being worn: {', '.join(kit[:4])}."


def _safety(ppe: str, activity: str, upload: Optional[Dict[str, Any]]) -> Tuple[str, List[str]]:
    """The wider safety reading for the upload, and the observations behind it.

    Deliberately downstream of `ppe` rather than beside it: a reviewer acting on
    "nobody is in a helmet" needs that on its own, and this is the question that
    folds it in with everything else visible **in the photograph being reviewed**.
    """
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
) -> Dict[str, Any]:
    """Every derived field for one row. Pure, and free.

    **The first argument is the photograph being judged and the second is only
    evidence about it.** Every observation below reads `upload_fields`; the
    reference reaches exactly two answers -- `progress`, which needs an earlier
    picture of the site to mean anything, and `stage_confidence`, which it can
    only lower. `quality_right` is filled and stored because the column exists,
    and `FLAG_RULES` does not read it.

    `pair` and `reason` are the model's answers, folded in so `same_site` and
    `summary` restate the decision rather than inventing a second one. Both are
    optional: a pair the model never judged still derives its whole observation
    half, which is what lets every comparison on an upload carry a full stage and
    safety reading for nothing.
    """
    upload = upload_fields or None
    reference = reference_fields or None

    quality_left = derive_quality(upload)
    quality_right = derive_quality(reference)

    upload_stage, reference_stage = _stage_of(upload), _stage_of(reference)
    stage, stage_basis = _stage(upload)
    agreed = upload_stage == reference_stage or not (upload_stage and reference_stage)
    progress, progress_note = derive_progress(upload, reference, left_date, right_date)
    floor_level, floor_note = _floor_level(upload)
    activity, activity_note = _site_activity(upload)
    ppe, ppe_note = _ppe(upload)
    safety, safety_observations = _safety(ppe, activity, upload)

    derived: Dict[str, Any] = {
        "quality_left": quality_left,
        "quality_right": quality_right,
        "quality_note": _quality_note(quality_left, upload),
        "same_site": _SAME_SITE.get(_text(pair), "indeterminate"),
        "stage": stage,
        "stage_basis": stage_basis,
        "stage_confidence": (
            _stage_confidence(upload, agreed) if stage_basis != "no_visual_evidence" else 0.0
        ),
        "indicators": _indicators(upload) if stage != "not_a_construction_site" else [],
        "progress": progress,
        "progress_note": progress_note,
        "floor_level": floor_level,
        "floor_level_note": floor_note,
        "structural_observations": _structural_observations(upload),
        "safety_compliance": safety,
        "ppe": ppe,
        "ppe_note": ppe_note,
        "safety_observations": safety_observations,
        "site_activity": activity,
        "workers_visible": _workers(upload),
        "activity_note": activity_note,
    }
    derived["summary"] = _summary(derived, reason, upload)
    return derived


def _stage(upload: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """The stage **this photograph** shows, and what it was read off.

    The upload's own reading, always. It used to take the newer of the two on the
    argument that the question is what the site is *at* -- but when the reference
    is the newer one, that reported a stage nobody photographed at this visit, on
    a row a reviewer reads as being about this visit. Whether the site moved on is
    `progress`'s question and it has both readings to answer it with.

    `stage_basis` is therefore `first_photograph` or `no_visual_evidence`, and
    never the two values that named the other side.
    """
    stage = _stage_of(upload)
    if stage is None:
        return "indeterminate", "no_visual_evidence"
    if stage == "not_a_construction_site":
        return "not_a_construction_site", "first_photograph"
    if is_ladder_stage(stage) or stage == "renovation":
        return stage, "first_photograph"
    # Read, but off the ladder and not a value this build knows -- reported as
    # `indeterminate` rather than snapped onto a rung it has no position on.
    return "indeterminate", "first_photograph"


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

    stage = derived["stage"]
    if stage == "not_a_construction_site":
        sentences.append("Neither shows building work.")
    elif stage != "indeterminate":
        sentences.append(f"The site reads as {stage_label(stage)}.")
        if derived["progress"] in ("no_change", "regressed"):
            sentences.append(derived["progress_note"])

    if derived["ppe"] in ("not_worn", "partly_worn"):
        sentences.append(derived["ppe_note"] or "Protective equipment is not being worn.")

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
