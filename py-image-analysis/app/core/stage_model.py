"""The construction-stage ladder, and what a stage is worth as progress.

`app/core/image_fields.py` already asks every image which stage of work it
shows. That field is a *closed enum*, which is what makes this module possible:
nine values, asked the same way of every photograph, so counting them across a
site is arithmetic rather than interpretation.

Two things are separated here on purpose, and the separation is the whole file:

  * **The ladder** -- which stages come before which. This is not a judgement
    call: excavation precedes the plinth, the plinth precedes the frame, the
    frame precedes the slab. It is stated once, here, and everything that orders
    a stage reads it.

  * **The completion model** -- what percentage of a building is done when it
    reaches a given stage. This *is* a judgement call, it is a commercial one,
    and nobody has made it yet. So it ships **empty**: `completion_pct` returns
    None, every response says `completion_basis: "unconfigured"`, and no number
    that could be quoted back as an estimate is invented to fill the gap. Set
    `STAGE_COMPLETION_PCT` and the same code answers with real percentages
    without another edit.

That is a deliberate refusal, not an omission. A thumb rule for "a slab means
72% done" that came from this file rather than from Shyam Steel would be
indistinguishable, in a report, from one that came from a quantity surveyor.

**Three stages sit off the ladder**, and reporting them as ordinal positions
would be wrong in three different ways:

  * `renovation` is work on a building that already stands. It is not a point
    on a new-build ladder -- a renovated house is not 40% of a house.
  * `indeterminate` is the model saying it cannot tell. It carries no position.
  * A null stage means `construction_present` was false: there is nothing being
    built in this photograph. Not applicable is not zero.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "LADDER",
    "LEGACY_STAGES",
    "OFF_LADDER",
    "OFF_LADDER_ANSWERS",
    "STAGE_COUNT",
    "CompletionModel",
    "completion_model",
    "is_ladder_stage",
    "ladder",
    "later_stage",
    "legacy_stages",
    "off_ladder_answers",
    "reset_completion_model",
    "stage_count",
    "stage_index",
    "stage_label",
]


# **The constants below are the SEED, not the ladder in force.** Stages are rows
# now -- added, renamed and deleted without a deploy, see `app/core/stage_ladder.py`
# -- and these tuples are what that module starts from and falls back to. Code that
# asks "which stages are there" calls `ladder()`, `off_ladder_answers()` and
# `stage_count()` below; code that imports `LADDER` by value is reading the seed,
# and would keep reading it after somebody added a stage.


# The stages in the order the work happens. A subset of the `construction_stage`
# enum in app/core/image_fields.py, and it has to stay a subset: a value that
# appears here and not there can never be observed, and one that appears there
# and not here is handled by `OFF_LADDER` below.
#
# **These names were changed once, and the change is not backwards compatible.**
# `plinth` was added between the foundation and the frame, `walls_masonry` was
# dropped, and rungs were renamed twice: `roofing_slab` -> `roof_slab` ->
# `slab_cast`,
# `plastering_finishing` -> `plaster_finishing`. Every image already read carries
# one of the OLD spellings in `image_scenes.construction_stage`, and this module
# deliberately does not alias them -- an alias table would quietly answer a
# question about a rung the photograph was never asked about. The stored values
# are rewritten instead, by `scripts/rename_construction_stages.py`, and until
# that has run an already-read image has no position on this ladder and reports
# as such. `plinth` can only ever appear on an image read after the change.
LADDER: Tuple[str, ...] = (
    "not_started",
    "excavation_foundation",
    # Its own rung rather than the tail of the foundation. Plinth is where the
    # substructure is signed off and the money moves -- the filled and levelled
    # base course a field officer can photograph and point at -- and folding it
    # into `excavation_foundation` made the longest, most-photographed part of a
    # small house a single reading.
    "plinth",
    "structural_frame",
    # **`slab_cast`, and it used to be `roof_slab`.** The old name asked a
    # question the photograph cannot answer: a slab cast over the second floor of
    # a planned G+3 and a slab that is the roof look identical, because the
    # difference between them is positional and not visual. The rung's PLACE on
    # this ladder was always right -- for any one floor, the slab above it is
    # cast after that floor's columns -- and only the name overreached.
    #
    # Whether a cast slab is the roof is decided in `app/core/floor_stage.py`,
    # against the CRM's planned floor count, and only where that count is known.
    "slab_cast",
    "plaster_finishing",
    "complete",
)

# Observed values that are real answers but not positions on the ladder. See the
# module docstring for why each one is excluded rather than slotted in.
#
# **`roof_slab` is here because of the rename above, and it is not a permanent
# member.** Every image read before the change carries it, and this module still
# refuses to alias -- mapping it to `slab_cast` would answer a question about one
# rung with a value the model gave to a differently-worded one, which is the same
# mistake the `roofing_slab` rename declined to make. Listing it off-ladder is the
# honest reading in the meantime: a real answer, from a real photograph, that no
# longer names a position. Those rows report no rung until
# `scripts/rename_construction_stages.py` is run over them -- and it deliberately
# has not been. The decision was that new readings would be right from now on,
# not that old ones would be rewritten.
#
# Split into the two things it holds, because they are not the same kind of fact
# and the suite has to be able to tell them apart:
#
#   OFF_LADDER_ANSWERS  values the model may still give today. They are in
#                       `image_fields.CONSTRUCTION_STAGES` and are real answers
#                       about a photograph that simply do not sit on a sequence.
#   LEGACY_STAGES       values the model may NO LONGER give, and that exist only
#                       on rows read before a rename. They are deliberately NOT in
#                       the questionnaire enum -- re-adding one there would put a
#                       retired question back in front of the model -- but they
#                       must still be recognised here, because the rows are real
#                       and a value this module refuses to recognise reads as
#                       corrupt rather than as old.
#
# `tests/test_stage_model.py` asserts the enum equals LADDER + OFF_LADDER_ANSWERS
# exactly, and that LEGACY_STAGES is disjoint from the enum. That pair of
# assertions is what the single equality used to buy, kept honest across a rename.
OFF_LADDER_ANSWERS: Tuple[str, ...] = ("renovation", "indeterminate")

LEGACY_STAGES: Tuple[str, ...] = ("roof_slab",)

OFF_LADDER: Tuple[str, ...] = OFF_LADDER_ANSWERS + LEGACY_STAGES

STAGE_COUNT = len(LADDER)


def _ladder():
    from app.core.stage_ladder import current

    return current()


def ladder() -> Tuple[str, ...]:
    """The rungs in force, in order."""
    return _ladder().names()


def off_ladder_answers() -> Tuple[str, ...]:
    """The real answers in force that carry no position."""
    return _ladder().off_names()


def legacy_stages() -> Tuple[str, ...]:
    """Every stage that has existed and is no longer answerable: retired and deleted."""
    return _ladder().retired_names()


def stage_count() -> int:
    return len(_ladder().rungs)


def is_ladder_stage(stage: Optional[str]) -> bool:
    """True only for a value with a position in the sequence of works."""
    return stage_index(stage) is not None


def stage_index(stage: Optional[str]) -> Optional[int]:
    """Where one stage sits, 0 for the first rung; None when it sits nowhere.

    None for `renovation`, for `indeterminate`, for a null stage, for a deleted
    stage and for anything off-enum -- different reasons, all of which mean the
    same thing to a caller trying to order it.
    """
    if not stage:
        return None
    return _ladder().index(stage)


def stage_label(stage: Optional[str]) -> str:
    """`slab_cast` -> `slab cast`, for a heading or a chart axis."""
    return str(stage).replace("_", " ") if stage else ""


def later_stage(left: Optional[str], right: Optional[str]) -> Optional[str]:
    """Whichever of two stages is further along, ignoring off-ladder values.

    The tie-break behind every consolidated reading in
    `app/core/site_progress.py`: when two stages carry the same weight, the more
    advanced one wins. A site whose photographs show both a standing frame and a
    slab being poured is at the slab -- the frame is still visible because it is
    still there, not because the work went back to it.
    """
    left_index, right_index = stage_index(left), stage_index(right)
    if left_index is None:
        return right if right_index is not None else None
    if right_index is None:
        return left
    return left if left_index >= right_index else right


class CompletionModel:
    """What each stage is worth, as a percentage, if anyone has said.

    Parsed from one setting rather than hard-coded so the numbers can be argued
    about and changed without a deployment: `STAGE_COMPLETION_PCT` is a comma
    separated list of `stage=percent`, and a stage left out of it has no
    percentage -- which is different from having 0.

    `configured` is false when the setting is blank, and that is the shipped
    default. Every consumer checks it and reports `unconfigured` rather than
    substituting a plausible number.
    """

    def __init__(
        self,
        raw: str = "",
        rungs: Optional[Tuple[str, ...]] = None,
        stored: Optional[Dict[str, float]] = None,
    ):
        self.raw = str(raw or "").strip()
        # The ladder this model was parsed against, captured once so a stage edit
        # halfway through a report cannot make one table disagree with itself.
        self.rungs: Tuple[str, ...] = tuple(rungs) if rungs is not None else ladder()
        self.percentages: Dict[str, float] = {}
        self.problems: List[str] = []
        # Percentages set on the stage rows themselves (`construction_stages.
        # completion_pct`). The setting wins when it is set at all -- it is the
        # older and more deliberate of the two -- and these answer otherwise.
        self.stored = {k: v for k, v in (stored or {}).items() if k in set(self.rungs)}
        self._parse()

    def _parse(self) -> None:
        if not self.raw:
            self.percentages = dict(self.stored)
            return
        known = set(self.rungs)
        for clause in self.raw.split(","):
            if not clause.strip():
                continue
            name, _, value = clause.partition("=")
            stage = name.strip().lower()
            if stage not in known:
                self.problems.append(
                    f"{name.strip()!r} is not a stage on the ladder; "
                    f"expected one of {', '.join(self.rungs)}"
                )
                continue
            try:
                percent = float(value.strip())
            except ValueError:
                self.problems.append(f"{stage}: {value.strip()!r} is not a number")
                continue
            if not 0.0 <= percent <= 100.0:
                self.problems.append(f"{stage}: {percent:g} is not a percentage between 0 and 100")
                continue
            self.percentages[stage] = percent
        # Progress that goes backwards along the ladder is a typo in the
        # setting, not a discovery about buildings, and it would make a site
        # look as though it had regressed when it had advanced. Reported rather
        # than corrected: which of the two numbers is wrong is not ours to say.
        ordered = [
            (stage, self.percentages[stage]) for stage in self.rungs if stage in self.percentages
        ]
        for (earlier, low), (later, high) in zip(ordered, ordered[1:]):
            if high < low:
                self.problems.append(
                    f"{later} is {high:g}% but the earlier {earlier} is {low:g}%; "
                    f"the ladder would run backwards"
                )
        if self.problems:
            logger.warning(
                "STAGE_COMPLETION_PCT has %d problem(s): %s",
                len(self.problems), "; ".join(self.problems[:4]),
            )

    @property
    def configured(self) -> bool:
        """Whether any usable percentage was supplied at all."""
        return bool(self.percentages)

    @property
    def basis(self) -> str:
        """One word for where a percentage came from, for the response to carry."""
        if not self.configured:
            return "unconfigured"
        return "stage_completion_pct" if self.raw else "stage_registry"

    def percent(self, stage: Optional[str]) -> Optional[float]:
        """The percentage for one stage, or None.

        None covers every reason at once: nothing configured, this stage left
        out of the configuration, an off-ladder stage, no stage at all. A caller
        that needs to tell those apart has `configured` and `stage_index`.
        """
        if not self.configured:
            return None
        return self.percentages.get(str(stage or "").strip().lower())

    def table(self) -> List[Dict[str, object]]:
        """The whole ladder as rows, for the stage-master endpoint.

        Every stage, in order, whether or not it has a percentage -- a stage
        with none is the interesting row, because it is the one that will answer
        `completion_pct: null`.
        """
        live = _ladder()
        rows = []
        for position, stage in enumerate(self.rungs):
            found = live.live(stage)
            rows.append({
                "stage": stage,
                "label": stage_label(stage),
                "index": position,
                "completion_pct": self.percentages.get(stage),
                "stage_id": found.stage_id if found is not None else None,
                "role": found.role if found is not None else None,
            })
        return rows


_model: Optional[CompletionModel] = None


def completion_model() -> CompletionModel:
    """The parsed completion model, rebuilt whenever the rungs in force change."""
    global _model
    live = _ladder()
    rungs = live.names()
    stored = {
        stage.name: stage.completion_pct for stage in live.rungs if stage.completion_pct is not None
    }
    if _model is None or _model.rungs != rungs or _model.stored != stored:
        from app.config import get_settings

        _model = CompletionModel(
            getattr(get_settings(), "stage_completion_pct", ""), rungs, stored
        )
    return _model


def reset_completion_model() -> None:
    """Drop the cached model. Used by tests and on config change."""
    global _model
    _model = None
