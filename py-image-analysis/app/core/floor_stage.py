"""One headline stage for a multi-storey site, resolved from the per-floor rows.

`construction_stage` in `app/core/image_fields.py` gives ONE rung for a whole
building, and on anything taller than a bungalow that is a lossy summary of the
question people are actually asking. A four-storey site with the ground floor
plastered, the first two framed and the top slab being cast is at four rungs at
once. Any single answer to it is wrong in one of two directions: the earliest rung
reads as a stalled site, and the latest reads as a nearly finished one.

So the questionnaire asks per floor -- `floor_stages`, an array of at most eight
`{floor_index, stage, work_complete, evidence}` -- and this module turns that
array into the pair a reader wants:

    "4th floor of 6 estimated -- structural frame"

**The rule, and it is the one that makes the answer useful.** The headline is the
**topmost floor with work still outstanding**. A completed lower floor is dropped
when a higher floor is still going, because a finished ground floor under an
active third floor says nothing about where the site is -- it is history. That is
the whole reason this is not simply `max(stage)` or `later_stage` over the rows:
on the ladder `plaster_finishing` outranks `structural_frame`, so a plastered
ground floor would outvote the frame going up two floors above it and report a
site as nearly finished on the strength of the part of it that was done first.

**Everything here is arithmetic over values already in hand.** No I/O, no model,
no spend. The floor count comes from the CRM (`app/core/project_floors.py`) and
the per-floor rows were paid for once when the image was read.

**Three things this module refuses to do**, and each is a number somebody would
otherwise assume:

  * It does not invent a floor. `floors_observed` counts what the photograph
    showed, and it is routinely fewer than the estimate -- a site photographed
    from the road shows the floors that face the road.
  * It does not clamp the observation to the estimate. A building three floors
    taller than the estimate captured at IHB creation is a building that grew, and
    `beyond_estimate` says so rather than hiding it. The estimate is the older of
    the two facts.
  * It does not require an estimate. With no project row the floor and the rung
    still resolve; only the "of N" is missing. A missing estimate must never
    suppress a reading that was actually made.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.core.stage_model import is_ladder_stage, stage_index, stage_label

# The one rung whose meaning is finished off here rather than in the
# questionnaire. See `_roof_call`. This is the SEED name; the rung is found by its
# `roof_slab` role, so renaming it does not switch the roof question off.
SLAB_CAST = "slab_cast"


def _is_slab(stage: Optional[str]) -> bool:
    """Whether a reading's rung is the one the roof question is asked of."""
    from app.core.stage_ladder import ROLE_ROOF_SLAB, current

    name = current().role_name(ROLE_ROOF_SLAB)
    return bool(stage) and name is not None and str(stage).strip().lower() == name


def _roof_call(stage: str, floor: Optional[int],
               floors_estimated: Optional[int]) -> Optional[bool]:
    """Is the slab in this reading the ROOF? True, False, or genuinely unknown.

    **This is the half of the question a photograph cannot answer.** A slab cast
    over the second floor of a planned G+3 and a slab that is the roof are the
    same picture -- the difference is positional, not visual -- so the probe is
    asked only whether a slab is being cast (`slab_cast`), and the position is
    supplied here from the CRM's own plan.

    The arithmetic is one line and the indexing is the whole of it. `floor_index`
    counts from the ground at 0, and `floors_estimated` is a COUNT that includes
    the ground floor, so the topmost planned floor is `floors_estimated - 1` and
    the slab above it is the roof:

        floor + 1 == floors_estimated   ->  the roof
        floor + 1 <  floors_estimated   ->  a floor slab; storeys still to come

    **Four separate reasons to answer None, and none of them is a shrug.**

      * the rung is not `slab_cast`. There is no slab in the reading to be the
        roof of anything, and False would read as "this is not the roof", which
        is a claim about a slab that does not exist.
      * no floor could be placed. The fallback path reads the building as a whole
        and has no floor index at all.
      * the CRM has no plan. `total_floor` is 0 on 50,862 of 382,189 project rows
        -- 13.3% -- and on those the question is simply unanswerable. Guessing
        `True` there would put a roof on every building whose plan was never
        filled in, which is the majority of the tall ones.
      * the build has passed its plan. Where `floor + 1 > floors_estimated` the
        estimate has already been proved wrong by the photograph, and a plan that
        is wrong about the height cannot be trusted to say where the top is. The
        reading reports `beyond_estimate` instead, which is the finding worth
        having.

    None therefore means "not established", never "no". Rendering it as "not the
    roof" would be the same class of mistake this rename was made to fix.
    """
    if not _is_slab(stage):
        return None
    if floor is None or floors_estimated is None or floors_estimated <= 0:
        return None
    if floor + 1 > floors_estimated:
        return None
    return floor + 1 == floors_estimated

__all__ = [
    "BASIS",
    "FloorReading",
    "FloorRow",
    "is_degenerate",
    "normalise_floors",
    "resolve",
]

# Where the headline came from. Recorded on every reading, because "the topmost
# working floor is at the frame" and "the whole building reads as the frame" are
# different claims of different strength and a column holding only the rung
# cannot tell them apart.
BASIS = ("floor_stages", "construction_stage", "none")

# Rungs that are not a position on the ladder, so a floor carrying one cannot be
# the headline on the strength of its rung alone: the off-ladder answers in force
# plus the reading that says the picture is not of building work. This is the SEED
# set; `_unplaceable()` is what the code reads.
_UNPLACEABLE = frozenset({"renovation", "indeterminate", "not_a_construction_site", ""})


def _unplaceable() -> frozenset:
    from app.core.stage_ladder import current

    return frozenset({*current().off_names(), "not_a_construction_site", ""})


@dataclass
class FloorRow:
    """One floor's reading, after coercion and dedup."""

    floor_index: int
    stage: str = ""
    work_complete: bool = False
    evidence: Optional[str] = None

    @property
    def placeable(self) -> bool:
        """Whether this row's rung has a position in the sequence of works."""
        return is_ladder_stage(self.stage)

    @property
    def outstanding(self) -> bool:
        """Whether there is work still to do on this floor.

        `work_complete` is the model's own answer and it wins. A floor at
        `complete` with `work_complete` false is a contradiction the model
        produced; it is treated as outstanding, because the flag is the field that
        was asked specifically about outstanding work and the rung is a summary.
        """
        return not self.work_complete

    def to_dict(self) -> Dict[str, Any]:
        return {
            "floor_index": self.floor_index,
            "stage": self.stage,
            "label": stage_label(self.stage),
            "work_complete": self.work_complete,
            "evidence": self.evidence,
        }


@dataclass
class FloorReading:
    """The headline, and every number behind it.

    `stage` is deliberately never returned on its own anywhere this is rendered:
    "structural frame" is a different statement from "the 4th floor of 6 is at the
    structural frame", and the second is the one this module exists to produce.
    """

    stage: str = ""
    floor: Optional[int] = None
    basis: str = "none"
    floors_observed: Optional[int] = None
    floors_estimated: Optional[int] = None
    beyond_estimate: Optional[bool] = None
    # Whether the slab in `slab_cast` is the ROOF. Three-state, and the None is
    # the honest majority case rather than a gap: see `_roof_call` below.
    is_roof: Optional[bool] = None
    note: str = ""
    floors: List[FloorRow] = field(default_factory=list)

    @property
    def rung_label(self) -> str:
        """The rung in words, with the slab named only as far as it is known.

        `slab_cast` is the one rung whose plain name is deliberately vague, because
        the questionnaire is no longer asked to guess what it cannot see. This is
        where the vagueness is repaid: with the CRM's floor count in hand the slab
        gets its real name, and without one it keeps the neutral one rather than
        being called a roof on a building that may have three more storeys coming.

            is_roof True   ->  roof slab
            is_roof False  ->  floor slab
            is_roof None   ->  slab cast
        """
        rung = stage_label(self.stage) or self.stage
        if not _is_slab(self.stage):
            return rung
        if self.is_roof is True:
            return "roof slab"
        if self.is_roof is False:
            return "floor slab"
        return rung

    @property
    def label(self) -> str:
        """The headline as one line, for a heading or a log."""
        if not self.stage:
            return "no stage could be read"
        rung = self.rung_label
        if self.floor is None:
            return rung
        where = _floor_name(self.floor)
        if self.floors_estimated:
            return f"{where} of {self.floors_estimated} estimated -- {rung}"
        return f"{where} -- {rung}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "label": stage_label(self.stage),
            "headline": self.label,
            "floor": self.floor,
            "basis": self.basis,
            "floors_observed": self.floors_observed,
            "floors_estimated": self.floors_estimated,
            "beyond_estimate": self.beyond_estimate,
            "is_roof": self.is_roof,
            "rung_label": self.rung_label,
            "note": self.note,
            "floors": [row.to_dict() for row in self.floors],
        }


def _floor_name(index: Optional[int]) -> str:
    """`0` -> `ground floor`, `3` -> `3rd floor`, `-1` -> `basement 1`."""
    if index is None:
        return ""
    if index < 0:
        return f"basement {abs(index)}"
    if index == 0:
        return "ground floor"
    suffix = "th"
    if index % 100 not in (11, 12, 13):
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(index % 10, "th")
    return f"{index}{suffix} floor"


def normalise_floors(rows: Any) -> List[FloorRow]:
    """The stored array as `FloorRow`s: deduped by floor, ground floor first.

    Takes whatever the row carries -- a fresh list of dicts, or the JSON a stored
    reading was written as -- because one function has to read both, exactly as
    `scene_verdict._list` does for the delimited list columns.

    **Duplicates are resolved towards the LESS finished reading**, and that is the
    conservative direction on purpose: two entries for one floor mean the model
    saw the floor twice and disagreed with itself, and reporting the more advanced
    of the two would let a contradiction advance a site. A floor with outstanding
    work beats the same floor marked complete; between two outstanding rows, the
    earlier rung wins.
    """
    found: Dict[int, FloorRow] = {}
    for entry in _entries(rows):
        index = _int(entry.get("floor_index"))
        if index is None:
            # A row with no floor is not about a floor. Dropped rather than filed
            # on the ground floor, which would put an unplaced reading on top of
            # the one place a photograph from the road can always see.
            continue
        row = FloorRow(
            floor_index=index,
            stage=str(entry.get("stage") or "").strip().lower(),
            work_complete=bool(entry.get("work_complete")),
            evidence=(str(entry["evidence"]).strip() or None)
            if entry.get("evidence") is not None else None,
        )
        standing = found.get(index)
        if standing is None or _less_finished(row, standing):
            found[index] = row
    return [found[index] for index in sorted(found)]


def _less_finished(candidate: FloorRow, standing: FloorRow) -> bool:
    """Whether `candidate` is the earlier reading of one floor. See `normalise_floors`."""
    if candidate.work_complete != standing.work_complete:
        return standing.work_complete  # the outstanding one wins
    left, right = stage_index(candidate.stage), stage_index(standing.stage)
    if left is None or right is None:
        return False
    return left < right


def is_degenerate(rows: List[FloorRow]) -> bool:
    """Whether the array is one answer repeated, rather than a reading per floor.

    **The failure mode `image_fields.py` warns about, observed live.** A bounded
    array of objects is the richest possible ground for a repetition loop -- every
    repeat is schema-legal and nothing but the item cap stops it -- and a real
    photograph produced exactly that: eight rows, floors 0 to 7, every one
    `plaster_finishing`, every one `work_complete: false`, every one carrying the
    same evidence verbatim ("exposed concrete and rebar"), filling the
    `max_items=8` cap precisely.

    Eight identical rows are not a reading of eight floors. Resolved as one, it
    reported "7th floor -- plaster finishing" for a building of about four storeys
    whose top floor was open rebar, and the evidence contradicted the rung it was
    attached to.

    Three or more, because two floors genuinely can share a rung and a
    description; three identical including the same evidence text is the loop.
    """
    if len(rows) < 3:
        return False
    first = rows[0]
    return all(
        row.stage == first.stage
        and row.work_complete == first.work_complete
        and (row.evidence or "") == (first.evidence or "")
        for row in rows[1:]
    )


def resolve(
    floor_rows: Any,
    whole_building_stage: Optional[str] = None,
    floors_estimated: Optional[int] = None,
    storeys_visible: Optional[int] = None,
) -> FloorReading:
    """The headline floor and rung for one photograph.

    `whole_building_stage` is `construction_stage` off the same questionnaire and
    is the fallback, not a competitor: it is used only when no floor could be read
    separately, and `basis` records which of the two answered. Every image
    ingested before `floor_stages` existed goes down that path, which is why it is
    a first-class outcome and not a degradation.

    `floors_estimated` is the CRM's own count, already decoded from
    `recomend_project_tbl.total_floor` by `app/core/project_floors.py`. None is
    ordinary -- 154,310 of the 418,327 dealers in `dealerhistory` have no project
    row at all -- and it costs only the "of N".

    `storeys_visible` is the SAME questionnaire's whole-building answer to "how
    many storeys can you actually count", and it is what the fallback path counts
    with. It is asked of every photograph and stored on 1,219 of 3,364 scenes,
    where `floor_stages` -- a later field -- is on 12. Ignoring it meant every
    reading that fell back reported no floor count at all and could never be
    compared with the estimate, while the count was sitting on the row unread.
    It is a weaker answer than `floor_stages`, because one number cannot say
    WHICH floor is at which rung, and the note says which of the two answered.
    """
    rows = normalise_floors(floor_rows)
    # One answer repeated is not a reading per floor. Dropped back to the
    # whole-building rung with the reason stated -- see `is_degenerate`.
    degenerate = is_degenerate(rows)
    if degenerate:
        rows = []
    estimated = _positive(floors_estimated)
    observed = _observed(rows)
    notes: List[str] = []

    if not rows:
        fallback = str(whole_building_stage or "").strip().lower()
        if fallback and fallback not in _unplaceable():
            # The whole-building storey count, which is asked of every photograph.
            # `basis` stays `construction_stage` -- it records what answered the
            # RUNG, and the rung still came from the whole-building reading.
            counted = _positive(storeys_visible)
            note = (
                "The per-floor answer was one reading repeated for every floor -- the same "
                "rung, the same evidence, filling the array -- which is a repetition loop "
                "and not a reading of that many floors. Dropped back to the whole-building "
                "rung, and no floor is named."
                if degenerate else
                "No floor could be read separately in this photograph, so the rung is "
                "the whole-building reading and no floor is named. That is the ordinary "
                "answer for a close-up, and for every image read before the per-floor "
                "question was asked."
            )
            if counted is not None:
                note += (
                    f" The photograph shows {counted} "
                    f"{'storey' if counted == 1 else 'storeys'}, counted for the building "
                    f"as a whole rather than floor by floor, so no rung is attached to any "
                    f"one of them."
                )
            return FloorReading(
                stage=fallback,
                floor=None,
                basis="construction_stage",
                floors_observed=counted,
                floors_estimated=estimated,
                # Always None on this path: the whole-building fallback places no
                # floor, so there is no index to measure the plan against.
                is_roof=_roof_call(fallback, None, estimated),
                beyond_estimate=(
                    None if estimated is None or counted is None else counted > estimated
                ),
                note=note,
                floors=[],
            )
        return FloorReading(
            basis="none",
            floors_estimated=estimated,
            note="Neither a per-floor reading nor a whole-building rung is on file for this "
                 "photograph, so there is no stage to report. That is missing evidence and "
                 "not a finding about the site.",
        )

    # The rule. Only floors with work outstanding can set the headline, and among
    # them the topmost wins -- see the module docstring for why this is not
    # `later_stage` over the rungs.
    outstanding = [row for row in rows if row.outstanding]
    if outstanding:
        headline = max(outstanding, key=lambda row: row.floor_index)
        dropped = [row for row in rows if row.work_complete
                   and row.floor_index < headline.floor_index]
        if dropped:
            notes.append(
                f"{len(dropped)} completed floor(s) below the "
                f"{_floor_name(headline.floor_index)} were left out of the headline: a "
                f"finished lower floor is history, not where the site is."
            )
        # A completed floor ABOVE the topmost working one is physically odd -- you
        # do not finish the third floor and go back to the second. Reported rather
        # than corrected: it is usually two photographs' worth of building read as
        # one, and which row is wrong is not ours to say.
        above = [row for row in rows if row.work_complete
                 and row.floor_index > headline.floor_index]
        if above:
            notes.append(
                f"A floor above it ({_floor_name(max(row.floor_index for row in above))}) "
                f"reads as complete, which is out of order for a building going up. Worth a "
                f"look at the photograph rather than trusting either row."
            )
    else:
        # Every floor finished. That is a building that looks done, and it is a
        # real reading -- not the absence of one.
        headline = max(rows, key=lambda row: row.floor_index)
        notes.append(
            "Every floor read as finished, so the headline is the topmost of them. This is "
            "what a completed building looks like to this reading, not a missing answer."
        )

    if not headline.placeable:
        notes.append(
            f"The {_floor_name(headline.floor_index)} reads as {headline.stage or 'nothing'}, "
            f"which has no position in the sequence of works, so the floor is named and the "
            f"rung is not orderable."
        )

    beyond = None
    if estimated is not None and observed is not None:
        beyond = observed > estimated
        if beyond:
            notes.append(
                f"{observed} floor(s) are visible against an estimate of {estimated} recorded "
                f"when the IHB was created. The estimate is the older of the two facts and is "
                f"not corrected here."
            )

    return FloorReading(
        stage=headline.stage,
        floor=headline.floor_index,
        basis="floor_stages",
        floors_observed=observed,
        floors_estimated=estimated,
        beyond_estimate=beyond,
        is_roof=_roof_call(headline.stage, headline.floor_index, estimated),
        note=" ".join(notes),
        floors=rows,
    )


def _observed(rows: List[FloorRow]) -> Optional[int]:
    """How many floors above ground the photograph showed.

    Counted from the highest index and not from `len(rows)`: a photograph that
    showed the ground floor and the third saw a building of at least four floors,
    not of two. Basements are excluded because they are not storeys -- a house
    with a basement and a ground floor is one floor tall with a hole under it, and
    counting the hole would make it two.
    """
    above = [row.floor_index for row in rows if row.floor_index >= 0]
    return max(above) + 1 if above else None


def _positive(value: Any) -> Optional[int]:
    """A floor count, or None. 0 is None here: the CRM stores 'not answered' as 0."""
    number = _int(value)
    return number if number is not None and number > 0 else None


def _entries(rows: Any) -> List[Dict[str, Any]]:
    """The array as a list of dicts, whichever way the caller holds it."""
    if rows is None:
        return []
    if isinstance(rows, str):
        import json

        text = rows.strip()
        if not text:
            return []
        try:
            rows = json.loads(text)
        except ValueError:
            return []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, (list, tuple)):
        return []
    return [entry for entry in rows if isinstance(entry, dict)]


def _int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
