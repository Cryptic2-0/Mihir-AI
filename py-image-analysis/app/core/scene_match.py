"""Comparing two images by what the vision model said about them.

Image-vector similarity answers "do these two pictures look alike". It says
nothing about whether they are the *same kind of site at the same stage of
work*, and two different sites photographed in the same light can score higher
against each other than one site photographed twice in different light.

The scene answers give a second, independent opinion, as `agreement`: how many
of the structured questionnaire fields the two images answer the same way. It
comes off the stored record, costs nothing to compute, and is the one a person
can check by eye.

There used to be a second signal beside it -- `scene_score`, a cosine between
the two scene descriptions, which meant embedding every description as its own
vector. It is gone. It bought semantic tolerance ("laying brick" agreeing with
"bricklaying") at the price of an `embedContent` call per ingest and another per
match, and it spent that on a number that sat in a 0.6-0.7 band whether the two
pictures were the same site or two unrelated ones -- the whole reason it needed
a configurable floor to be rescaled off before it could be blended at all. The
structured fields answer the same question for free.

`agreement` does not replace the image score. It is blended with it, and the
weight is configurable, so the image-only behaviour is one setting away.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# Compared for exact equality. All three are enums at the schema level, so a
# near-miss cannot make two identical scenes look different.
LABEL_FIELDS = ("scene", "construction_state", "activity_level")
# Compared as sets, by Jaccard overlap -- order and count vary between two
# looks at the same site, membership does not. `ppe_observed` belongs here and
# not above: it is a list of what is being worn, and one model listing
# helmet-then-gloves where another listed gloves-then-helmet is agreement.
LIST_FIELDS = ("equipment", "materials", "ppe_observed")

# The two fields that hold a construction stage. Stages can be renamed, and a
# photograph read before the rename stores the old word, so equality is taken on
# what each word is called NOW -- otherwise one stage under two names reads as a
# disagreement between two photographs of the same site.
_STAGE_FIELDS = ("construction_stage", "construction_state")


def _stage_word(name: str, value: Any) -> Any:
    if name not in _STAGE_FIELDS or not value:
        return value
    from app.core.stage_ladder import live_name

    return live_name(str(value).strip().lower())


@dataclass
class SceneComparison:
    """How alike two images' scene answers are."""

    agreement: Optional[float] = None
    combined_score: float = 0.0
    image_score: float = 0.0
    matched_fields: List[str] = field(default_factory=list)
    differing_fields: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agreement": _round(self.agreement),
            "combined_score": _round(self.combined_score) or 0.0,
            "image_score": _round(self.image_score) or 0.0,
            "matched_fields": list(self.matched_fields),
            "differing_fields": list(self.differing_fields),
        }


def _round(value: Optional[float]) -> Optional[float]:
    return None if value is None else round(float(value), 4)


def jaccard(left, right) -> Optional[float]:
    """Overlap of two item lists, case-insensitively.

    `None` when both lists are empty, which is *no evidence* rather than perfect
    agreement. It used to score 1.0, on the reasoning that "neither picture has
    machinery in it" is something the two have in common. It is -- but it is
    something almost every pair has in common, and three of these fields are
    empty on most site photographs. So the average was being pulled towards 1.0
    by three fields that had not distinguished anything, and `agreement` stopped
    separating a real duplicate from an unrelated picture of the same kind of
    wall. A field neither image has an answer for is skipped, like every other
    field neither image has an answer for.

    A one-sided empty list is still a real disagreement and still scores 0.0:
    one photograph has a cement mixer in it and the other does not.
    """
    a = {str(item).strip().lower() for item in (left or []) if str(item).strip()}
    b = {str(item).strip().lower() for item in (right or []) if str(item).strip()}
    union = a | b
    if not union:
        return None
    return len(a & b) / len(union)


def compare_fields(query: Dict[str, Any], candidate: Optional[Dict[str, Any]]) -> SceneComparison:
    """Field-by-field agreement between the query's answers and a stored record.

    Fields the candidate has no value for are skipped rather than counted as
    disagreement, so a record written before a field existed does not drag its
    image down the ranking.
    """
    result = SceneComparison()
    if not candidate:
        return result

    scored: List[float] = []
    for name in LABEL_FIELDS:
        left, right = _stage_word(name, query.get(name)), _stage_word(name, candidate.get(name))
        if not left or not right:
            continue
        same = str(left).strip().lower() == str(right).strip().lower()
        scored.append(1.0 if same else 0.0)
        (result.matched_fields if same else result.differing_fields).append(name)

    left_count, right_count = query.get("people_count"), candidate.get("people_count")
    if left_count is not None and right_count is not None:
        same = int(left_count) == int(right_count)
        scored.append(1.0 if same else 0.0)
        (result.matched_fields if same else result.differing_fields).append("people_count")

    for name in LIST_FIELDS:
        # Absent and empty are different answers. An empty list means the model
        # looked and saw no machinery, which is comparable; a missing key means
        # the field was never recorded, which is not.
        if name not in candidate:
            continue
        overlap = jaccard(query.get(name), candidate.get(name))
        # None when both are empty: neither picture answered, so there is nothing
        # to agree or disagree about and the field is left out of the average.
        if overlap is None:
            continue
        scored.append(overlap)
        # Half or more of the union in common reads as "the same things are
        # here"; below that the two lists are describing different sites.
        (result.matched_fields if overlap >= 0.5 else result.differing_fields).append(name)

    result.agreement = sum(scored) / len(scored) if scored else None
    return result


# --- the whole questionnaire, field by field -------------------------------------
#
# `compare_fields` above reads six legacy columns. This reads every field the
# questionnaire in `app/core/image_fields.py` asks, which is what the verdict's
# scene comparison is: measured 2026-09-17 over 1,916 stored photographs, telling
# a dealer's own photographs apart from another dealer's, it scores AUC 0.827 on
# its own against 0.665 for `scene_verdict._place_agreement`'s seven durable
# fields. More fields, each weakly informative, beat a few chosen ones.

# Never compared: prose written fresh on every look, and a nested schedule.
_UNCOMPARED = frozenset({"description", "floor_stages"})
# Answers that say the question could not be settled. They drop the field the
# way a null does, rather than disagreeing with a real reading.
_SILENT = frozenset({"", "indeterminate", "not_visible", "unknown"})


def questionnaire_agreement(
    left: Optional[Dict[str, Any]], right: Optional[Dict[str, Any]]
) -> SceneComparison:
    """How much of the stored questionnaire two photographs answer alike.

    Enums and flags agree on equality, counts within one of each other, lists
    and free text by word overlap. A field either side left unanswered drops
    out of the average rather than scoring zero, for the reason `jaccard` gives.
    `agreement` is None when no field was answered on both sides.
    """
    from app.core.image_fields import FIELDS

    result = SceneComparison()
    if not left or not right:
        return result
    scored: List[float] = []
    for spec in FIELDS:
        name = spec["name"]
        if name in _UNCOMPARED or name not in left or name not in right:
            continue
        agreed = _field_agreement(
            spec["kind"], _stage_word(name, left.get(name)), _stage_word(name, right.get(name))
        )
        if agreed is None:
            continue
        scored.append(agreed)
        (result.matched_fields if agreed >= 0.5 else result.differing_fields).append(name)
    result.agreement = sum(scored) / len(scored) if scored else None
    return result


def _field_agreement(kind: str, left: Any, right: Any) -> Optional[float]:
    if left is None or right is None:
        return None
    if kind in ("enum", "bool"):
        one, two = str(left).strip().lower(), str(right).strip().lower()
        if one in _SILENT or two in _SILENT:
            return None
        return 1.0 if one == two else 0.0
    if kind in ("int", "number"):
        try:
            return 1.0 if abs(float(left) - float(right)) <= 1 else 0.0
        except (TypeError, ValueError):
            return None
    if kind == "list":
        from app.core.scene_record import split_list

        return jaccard(split_list(left), split_list(right))
    if kind == "text":
        one, two = _words(left), _words(right)
        if not one or not two:
            return None
        return len(one & two) / len(one | two)
    return None


def _words(value: Any) -> set:
    text = "".join(ch if ch.isalnum() else " " for ch in str(value).lower())
    return {word for word in text.split() if len(word) > 1}


def combined_score(
    image_score: float,
    comparison: SceneComparison,
    scene_weight: float,
) -> float:
    """Blend the image score with the field agreement, where there is any.

    With no scene evidence at all -- an un-probed image, or a candidate whose
    record answers none of the fields the query does -- the result is exactly
    the image score, which is how an image nothing was ever asked about ranks.

    The blend is what re-orders the list the reviewer reads; it is *not* what the
    threshold is applied to. See `_decide` in the main API, which asks for the
    best image score rather than reading the top of this ranking.
    """
    if comparison.agreement is None or scene_weight <= 0:
        return float(image_score)
    weight = min(max(float(scene_weight), 0.0), 1.0)
    return (1.0 - weight) * float(image_score) + weight * float(comparison.agreement)


def record_from_metadata(metadata: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Rebuild the scene record from a vector's metadata alone.

    Ingestion writes the whole record twice on purpose -- to `image_scenes`, and
    onto the vector -- so that a search hit is answerable from the vector row by
    itself: a candidate comes back with its answers attached, with no second
    query and no join, which is what keeps a hundred-candidate search to one
    read. The table remains the thing you query and export; this is
    the same data arriving by the other route.

    Returns None only when the metadata carries no scene at all -- a vector
    written before the probe existed, or one whose probe failed.
    """
    if not metadata:
        return None
    from app.core.image_fields import LIST_FIELDS as FIELD_LISTS, MODEL_FIELDS
    from app.core.scene_record import split_list

    if not any(metadata.get(name) for name in LABEL_FIELDS):
        return None
    # The whole questionnaire, where the vector carries it. Lists were joined
    # on the way in because the metadata document holds scalars; they are split
    # back here so a record rebuilt from metadata reads the same as one from
    # `image_scenes`.
    questionnaire = {
        name: split_list(metadata[name], comma_ok=True) if name in FIELD_LISTS else metadata[name]
        for name in MODEL_FIELDS
        if name in metadata
    }
    return {
        **questionnaire,
        "people_count": metadata.get("people_count"),
        "scene": metadata.get("scene"),
        "construction_state": metadata.get("construction_state"),
        "activity_level": metadata.get("activity_level"),
        "ppe_observed": split_list(metadata.get("ppe_observed"), comma_ok=True),
        "equipment": split_list(metadata.get("equipment"), comma_ok=True),
        "materials": split_list(metadata.get("materials"), comma_ok=True),
        "summary": metadata.get("summary"),
        # Written by ingestion from the same release onwards. Older vectors
        # simply have None here, which is what they had before.
        "scene_text": metadata.get("scene_text"),
        "created_at": metadata.get("ingested_at"),
    }
