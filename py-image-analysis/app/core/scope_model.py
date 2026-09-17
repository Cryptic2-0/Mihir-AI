"""How big the project is, and the four stages a site moves through.

Two determinations, and they answer different questions about the same
photograph:

    SCOPE   how big the thing being built is
    STAGE   how far through building it the site has got

Both are needed before anybody can be asked how long it will take, which is the
question all of this exists to set up. A stage on its own cannot answer it -- a
site at the structural stage is three weeks from the next one if it is a single
room and five months if it is four floors over a large footprint. The stage says
*what* is happening and the scope says *how much of it*.

**Scope is a size and nothing else.** It is two values read off the photograph --
how much ground the building covers, and how many storeys it will finish with --
multiplied into a gross built area and bucketed into `small`, `medium` or
`large`. It is deliberately not a taxonomy of what kind of building it is. A
category would have to be argued about, would not multiply, and would not answer
the question a duration needs answered, which is arithmetic: how much building
is there.

**The four stages are universal.** Every site gets the same four, in the same
order, so two sites can be compared:

    substructure -> structure -> envelope -> finishing

`app/core/stage_model.py` already records a seven-rung stage on every image, and
`SLOT_RUNGS` below collapses those seven into these four. There is one wrinkle
and it is worth the code: `structural_system` decides whether casting the roof
slab is holding the building up or closing it in. In an RCC frame the slab is
cast with the skeleton and IS the structural work; on a load-bearing house it
lands on walls that already stand, and what it does is close the building. That
is not a scope question -- it does not change how big the building is -- so it is
kept here as an input to reading the stage, and not as part of the scope.

**Renovation and `indeterminate` still get no stage**, which is the refusal
`stage_model.py` makes and this module inherits: work on a building that already
stands is not a point on a sequence for building one.

**Nothing here calls Gemini.** This module answers "how big" and "which of four"
from values already recorded at ingest. How long it will take is the question in
`app/core/site_forecast.py`, and it is asked with both of these answers in hand.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "FOOTPRINT_BANDS",
    "FOOTPRINT_SQFT",
    "SIZE_CLASSES",
    "SIZE_THRESHOLDS",
    "SLOTS",
    "SLOT_COUNT",
    "SLOT_RUNGS",
    "STRUCTURAL_SYSTEMS",
    "WORKS",
    "Scope",
    "SlotPosition",
    "consolidate_scope",
    "gross_area_sqft",
    "is_slot",
    "later_slot",
    "size_class",
    "slot_for_rung",
    "slot_index",
    "slot_label",
    "slot_position",
    "works_for",
]


# --- scope: how big -------------------------------------------------------------

FOOTPRINT_BANDS: Tuple[str, ...] = (
    "under_500_sqft",
    "500_1500_sqft",
    "1500_4000_sqft",
    "over_4000_sqft",
    "indeterminate",
)

# One area per band, for turning a band and a storey count into a number that
# can be compared against a threshold. Stated here so the arithmetic can be read
# rather than inferred from its outcome.
#
# `over_4000_sqft` is the band's FLOOR and not a midpoint, because the band is
# open-ended: a midpoint would be an invented ceiling, and inventing the ceiling
# of the largest band is how the biggest project in the corpus gets under-sized.
# It makes the area a lower bound for that band, which is the honest direction
# for it to be wrong in.
FOOTPRINT_SQFT: Dict[str, float] = {
    "under_500_sqft": 350.0,
    "500_1500_sqft": 1000.0,
    "1500_4000_sqft": 2750.0,
    "over_4000_sqft": 4000.0,
}

SIZE_CLASSES: Tuple[str, ...] = ("small", "medium", "large", "indeterminate")

# Gross built area, in square feet, at or above which a project is medium and
# then large. A bucketing of a measured input, not a claim about how long
# anything takes -- that claim is not made in this file. Where a builder draws
# the line between a medium and a large job is a commercial judgement, so both
# numbers are here to be changed rather than buried in a comparison.
SIZE_THRESHOLDS: Tuple[float, float] = (1500.0, 6000.0)


def gross_area_sqft(
    footprint_band: Optional[str],
    storeys_planned: Optional[int] = None,
) -> Optional[float]:
    """Footprint times storeys, in square feet, or None when unreadable.

    Deliberately crude and deliberately visible. `FOOTPRINT_SQFT` states the
    figure used for each band, the storey count is what the model counted, and
    the product is reported beside the class it produced -- so a reader who
    disagrees with the size can see which of the two inputs to argue with rather
    than being handed a word.

    A null storey count is treated as one storey rather than as unknown. For
    this corpus that is the right default and it is a measured one: the largest
    account type is 351,080 IHB OWNERs building one house each. It biases the
    area DOWN, which keeps an unread storey count from inflating a project into
    `large`.
    """
    band = str(footprint_band or "").strip().lower()
    area = FOOTPRINT_SQFT.get(band)
    if area is None:
        return None
    storeys = storeys_planned if isinstance(storeys_planned, int) and storeys_planned > 0 else 1
    return round(area * float(storeys), 1)


def size_class(
    footprint_band: Optional[str],
    storeys_planned: Optional[int] = None,
    thresholds: Optional[Tuple[float, float]] = None,
) -> str:
    """`small`, `medium`, `large` or `indeterminate` from the two read values.

    `indeterminate` when the footprint could not be read, and it travels all the
    way to the forecast: a site of unknown size is asked about as a site of
    unknown size, not as a small one.
    """
    area = gross_area_sqft(footprint_band, storeys_planned)
    if area is None:
        return "indeterminate"
    medium_at, large_at = thresholds or SIZE_THRESHOLDS
    if area >= large_at:
        return "large"
    if area >= medium_at:
        return "medium"
    return "small"


@dataclass
class Scope:
    """How big one site's project is, consolidated from its photographs.

    Every field is either an answer the questionnaire gave or arithmetic over
    two of them. Nothing here was concluded by a model: the conclusion is the
    duration, and it is asked later, with this in hand.
    """

    footprint_band: str = "indeterminate"
    storeys_planned: Optional[int] = None
    size: str = "indeterminate"
    gross_area_sqft: Optional[float] = None
    # Not part of the scope -- it says nothing about how big the building is.
    # Carried alongside because reading the STAGE needs it, and it is read from
    # the same photographs at the same time. See `slot_for_rung`.
    structural_system: str = "indeterminate"
    footprint_agreement: float = 0.0
    system_agreement: float = 0.0
    images_counted: int = 0
    images_read: int = 0
    votes: Dict[str, Dict[str, float]] = field(default_factory=dict)
    message: str = ""

    @property
    def known(self) -> bool:
        """Whether the size was actually read, as against defaulted."""
        return self.size != "indeterminate"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "footprint_band": self.footprint_band,
            "storeys_planned": self.storeys_planned,
            "size": self.size,
            "gross_area_sqft": self.gross_area_sqft,
            "structural_system": self.structural_system,
            "footprint_agreement": round(self.footprint_agreement, 4),
            "system_agreement": round(self.system_agreement, 4),
            "images_counted": self.images_counted,
            "images_read": self.images_read,
            "known": self.known,
            "votes": {
                name: {value: round(weight, 6) for value, weight in tally.items()}
                for name, tally in self.votes.items()
            },
            "message": self.message,
        }


# --- the four stages --------------------------------------------------------------

SLOTS: Tuple[str, ...] = ("substructure", "structure", "envelope", "finishing")

SLOT_COUNT = len(SLOTS)

_SLOT_INDEX: Dict[str, int] = {slot: position for position, slot in enumerate(SLOTS)}

STRUCTURAL_SYSTEMS: Tuple[str, ...] = (
    "load_bearing_masonry",
    "rcc_frame",
    "steel_frame",
    "indeterminate",
)

# What each stage physically is. Carried on the response because "structure" on
# its own is not something a field officer can check against what they are
# looking at, and "columns and beams cast, slabs poured floor by floor" is.
WORKS: Dict[str, Dict[str, str]] = {
    "load_bearing_masonry": {
        "substructure": "excavation, footings and plinth up to ground level",
        "structure": "load-bearing walls raised -- these walls carry the roof",
        "envelope": "roof slab cast onto the walls, openings closed",
        "finishing": "plaster, flooring, joinery, paint and fixtures",
    },
    "rcc_frame": {
        "substructure": "excavation, footings, pile or raft, plinth beam",
        "structure": "columns and beams cast, slabs poured floor by floor",
        "envelope": "infill masonry between the frames, openings, waterproofing",
        "finishing": "plaster, flooring, joinery, paint and fixtures",
    },
    "steel_frame": {
        "substructure": "excavation, pad or raft foundations, holding-down bolts",
        "structure": "steel columns and rafters erected and bolted up",
        "envelope": "roof and wall sheeting, cladding, openings",
        "finishing": "flooring, doors, services and paint",
    },
    "indeterminate": {
        "substructure": "work below plinth level",
        "structure": "the load-carrying elements going up",
        "envelope": "the building being closed in",
        "finishing": "surfaces and fittings",
    },
}

# The seven recorded rungs collapsed into the four stages. One table per
# structural system, and the difference between them is the only reason this is a
# table rather than a dict literal.
#
# **There is exactly one divergence left, and it is the slab.** `slab_cast` is
# `structure` under an RCC frame and `envelope` under everything else, because in
# a frame the slab is cast WITH the skeleton and is the load-carrying work, while
# on a load-bearing house it lands on walls that are already finished and what it
# does is close the building in. A steel shed's roof is sheeting bolted to
# rafters, which is closing in as well.
#
# That used to be two divergences. `walls_masonry` was the other, and it was the
# sharper one -- `structure` under masonry, `envelope` under a frame -- but the
# rung no longer exists: raising load-bearing walls is `structural_frame` on the
# current ladder, and infill panels between standing frames are not a rung at
# all. So three of these four tables are now identical, and they are kept apart
# anyway: they are the surface where a system-specific reading is stated, and
# collapsing them would mean re-deriving which system diverges the next time one
# does.
SLOT_RUNGS: Dict[str, Dict[str, str]] = {
    "load_bearing_masonry": {
        "not_started": "substructure",
        "excavation_foundation": "substructure",
        "plinth": "substructure",
        # Columns on a load-bearing house are usually lintels, a porch frame or
        # a corner column rather than a frame. Either way this rung is the
        # load-carrying work going up, which is what `structure` means.
        "structural_frame": "structure",
        "slab_cast": "envelope",
        "plaster_finishing": "finishing",
        "complete": "finishing",
    },
    "rcc_frame": {
        "not_started": "substructure",
        "excavation_foundation": "substructure",
        "plinth": "substructure",
        "structural_frame": "structure",
        # The one divergence: cast with the frame, so it is the structural work.
        #
        # **And so NO rung maps to `envelope` under this system.** That is a real
        # consequence of the current ladder and not an omission here: closing in
        # a framed building is the infill masonry between the standing frames,
        # the ladder has no rung for it -- `structural_frame` is the frame going
        # up and `plaster_finishing` is a building already closed -- so the work
        # exists and is not separately observable. A framed site therefore reads
        # substructure -> structure -> finishing, and `envelope` shows up only in
        # `remaining_slots`, which is where the forecast needs it. Mapping the
        # slab to `envelope` to fill the gap would be worse: it would report a
        # framed building as closed in at the moment its skeleton was finished.
        "slab_cast": "structure",
        "plaster_finishing": "finishing",
        "complete": "finishing",
    },
    "steel_frame": {
        "not_started": "substructure",
        "excavation_foundation": "substructure",
        "plinth": "substructure",
        "structural_frame": "structure",
        # A steel shed's roof is sheeting on the rafters, not a slab being cast.
        "slab_cast": "envelope",
        "plaster_finishing": "finishing",
        "complete": "finishing",
    },
    # No system read, so no claim about what the slab is doing. This preserves
    # `stage_model.LADDER`'s own ordering exactly, and it is what every image
    # ingested before these fields existed will use.
    "indeterminate": {
        "not_started": "substructure",
        "excavation_foundation": "substructure",
        "plinth": "substructure",
        "structural_frame": "structure",
        "slab_cast": "envelope",
        "plaster_finishing": "finishing",
        "complete": "finishing",
    },
}


def is_slot(slot: Optional[str]) -> bool:
    return bool(slot) and slot in _SLOT_INDEX


def slot_index(slot: Optional[str]) -> Optional[int]:
    if not slot:
        return None
    return _SLOT_INDEX.get(str(slot).strip().lower())


def slot_label(slot: Optional[str]) -> str:
    name = str(slot or "").strip().lower()
    return name if name in _SLOT_INDEX else ""


def later_slot(left: Optional[str], right: Optional[str]) -> Optional[str]:
    """Whichever of two stages is further along. The tie-break for a reading."""
    left_index, right_index = slot_index(left), slot_index(right)
    if left_index is None:
        return right if right_index is not None else None
    if right_index is None:
        return left
    return left if left_index >= right_index else right


def slot_for_rung(
    stage: Optional[str],
    structural_system: Optional[str] = None,
) -> Optional[str]:
    """One recorded `construction_stage` as one of the four stages.

    None when the rung has no position: `renovation`, `indeterminate`, a null
    stage, anything off-enum. Those are the same four cases
    `stage_model.stage_index` returns None for.

    An unrecognised system falls back to the `indeterminate` table rather than
    raising: a value this module has not heard of must not cost a reading that
    the scope-blind collapse can still produce.
    """
    rung = str(stage or "").strip().lower()
    if not rung:
        return None
    system = str(structural_system or "").strip().lower()
    # Off the stage rows rather than `SLOT_RUNGS`, which is now only their seed: a
    # stage added at runtime carries its own phase, or inherits the phase of the
    # rung below it -- see `stage_ladder.Ladder.phase`.
    from app.core.stage_ladder import current

    return current().phase(system if system in SLOT_RUNGS else "indeterminate", rung)


def works_for(slot: Optional[str], structural_system: Optional[str] = None) -> str:
    """What this stage physically is, for this structural system, in one clause."""
    system = str(structural_system or "").strip().lower()
    table = WORKS.get(system) or WORKS["indeterminate"]
    return table.get(str(slot or "").strip().lower(), "")


def next_slot(slot: Optional[str]) -> Optional[str]:
    """The stage after this one, or None when this is the last."""
    position = slot_index(slot)
    if position is None or position + 1 >= SLOT_COUNT:
        return None
    return SLOTS[position + 1]


def remaining_slots(slot: Optional[str]) -> Tuple[str, ...]:
    """The stages still to come after this one. Empty at `finishing`.

    What the duration-to-completion question is actually about, so it is stated
    once here rather than recomputed by every caller that needs to name them.
    """
    position = slot_index(slot)
    if position is None:
        return ()
    return SLOTS[position + 1:]


@dataclass
class SlotPosition:
    """Where a site is among the four stages, and what that stage is.

    `fraction` is `(index + 1) / 4` -- the position of a stage in a list of
    stages. It is **not** a percentage of the work done: reaching the last stage
    is 1.0 by this measure and a building with no plaster on it in fact. The
    percentage-of-work question is `stage_model.completion_model`, which ships
    unconfigured on purpose, and nothing here fills that gap in.
    """

    slot: Optional[str] = None
    label: str = ""
    index: Optional[int] = None
    count: int = SLOT_COUNT
    fraction: Optional[float] = None
    works: str = ""
    next: Optional[str] = None
    remaining: Tuple[str, ...] = ()
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "slot": self.slot,
            "label": self.label,
            "index": self.index,
            "count": self.count,
            "fraction": self.fraction,
            "works": self.works,
            "next": self.next,
            "remaining": list(self.remaining),
            "note": self.note,
        }


def slot_position(
    slot: Optional[str],
    structural_system: Optional[str] = None,
) -> SlotPosition:
    """One stage placed among the four, with the works it stands for."""
    position = SlotPosition()
    name = str(slot or "").strip().lower() or None
    if not name or not is_slot(name):
        position.note = "No stage could be read for this site."
        return position

    position.slot = name
    position.label = slot_label(name)
    position.index = slot_index(name)
    position.fraction = round((position.index + 1) / SLOT_COUNT, 4)
    position.works = works_for(name, structural_system)
    position.next = next_slot(name)
    position.remaining = remaining_slots(name)
    if position.next is None:
        position.note = "This is the last stage; there is no next one to reach."
    return position


# --- consolidating several photographs ---------------------------------------------


def _tally(
    answers: List[Tuple[Optional[str], float]],
    values: Tuple[str, ...],
    unknown: str = "indeterminate",
) -> Tuple[str, float, Dict[str, float]]:
    """Weighted vote over one closed enum, as (winner, agreement, votes).

    `indeterminate` never wins on its own. A photograph that could not tell what
    it was looking at is one abstaining, not evidence that the site is
    unknowable -- so it is tallied and shown, and the winner is taken from the
    answers that committed. The site comes back `indeterminate` only when
    nothing committed at all, which is a different fact, and this is how the two
    stay apart.
    """
    votes: Dict[str, float] = {}
    for value, weight in answers:
        name = str(value or "").strip().lower()
        if not name or name not in values or weight <= 0.0:
            continue
        votes[name] = votes.get(name, 0.0) + weight

    committed = {name: weight for name, weight in votes.items() if name != unknown}
    if not committed:
        return unknown, 0.0, votes
    order = {name: position for position, name in enumerate(values)}
    winner = min(committed, key=lambda name: (-committed[name], order.get(name, 99)))
    total = sum(votes.values())
    return winner, (committed[winner] / total if total > 0 else 0.0), votes


def consolidate_scope(
    readings: List[Dict[str, Any]],
    thresholds: Optional[Tuple[float, float]] = None,
) -> Scope:
    """How big the project is, from every photograph that could say.

    `readings` is a list of `{"footprint_band": ..., "storeys_planned": ...,
    "structural_system": ..., "weight": float}` -- the same trust weighting the
    stage reading uses, passed in rather than recomputed so there is one
    definition of what a photograph is worth.

    **The storey count takes the maximum, not the vote.** The footprint is a
    majority, because two photographs of one building should agree about how
    much ground it covers. Storeys are different: a photograph taken close to
    the wall sees two floors of a four-floor building and is not wrong, it is
    cropped. The highest count anybody saw is the one supported by evidence, and
    voting on it would report a building shorter than one of its own pictures.
    """
    scope = Scope(images_read=len(readings))
    weighted = [r for r in readings if float(r.get("weight") or 0.0) > 0.0]
    scope.images_counted = len(weighted)
    if not weighted:
        scope.message = (
            "No photograph of this site could say how big the project is, so its "
            "size is unread."
        )
        return scope

    def column(name: str) -> List[Tuple[Optional[str], float]]:
        return [(r.get(name), float(r.get("weight") or 0.0)) for r in weighted]

    scope.footprint_band, scope.footprint_agreement, footprint_votes = _tally(
        column("footprint_band"), FOOTPRINT_BANDS
    )
    scope.structural_system, scope.system_agreement, system_votes = _tally(
        column("structural_system"), STRUCTURAL_SYSTEMS
    )
    scope.votes = {
        "footprint_band": footprint_votes,
        "structural_system": system_votes,
    }

    storeys = [
        int(r["storeys_planned"])
        for r in weighted
        if isinstance(r.get("storeys_planned"), int) and int(r["storeys_planned"]) > 0
    ]
    scope.storeys_planned = max(storeys) if storeys else None

    scope.gross_area_sqft = gross_area_sqft(scope.footprint_band, scope.storeys_planned)
    scope.size = size_class(scope.footprint_band, scope.storeys_planned, thresholds)
    scope.message = _scope_message(scope)
    return scope


def _scope_message(scope: Scope) -> str:
    if not scope.known:
        return (
            f"{scope.images_counted} photograph(s) read and none could judge the "
            f"footprint, so the size is not classed and the duration will be asked "
            f"for a project of unknown size."
        )
    parts = [f"about {scope.gross_area_sqft:g} sqft gross"]
    if scope.storeys_planned:
        parts.append(f"{scope.storeys_planned} storey(s)")
    parts.append(f"read as {scope.size}")
    body = ", ".join(parts)
    if scope.footprint_agreement < 0.5:
        body += (
            f"; the photographs disagreed about the footprint "
            f"({scope.footprint_agreement * 100:.0f}% agreement), so treat the size as weak"
        )
    return body + "."
