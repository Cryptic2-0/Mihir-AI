"""The construction-stage ladder, and what a stage is worth as progress.

`app/core/image_fields.py` already asks every image which stage of work it
shows. That field is a *closed enum*, which is what makes this module possible:
nine values, asked the same way of every photograph, so counting them across a
site is arithmetic rather than interpretation.

Two things are separated here on purpose, and the separation is the whole file:

  * **The ladder** -- which stages come before which. This is not a judgement
    call: excavation precedes the frame, the frame precedes the walls. It is
    stated once, here, and everything that orders a stage reads it.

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
    "OFF_LADDER",
    "STAGE_COUNT",
    "CompletionModel",
    "completion_model",
    "is_ladder_stage",
    "later_stage",
    "reset_completion_model",
    "stage_index",
    "stage_label",
]


# The stages in the order the work happens. A subset of the `construction_stage`
# enum in app/core/image_fields.py, and it has to stay a subset: a value that
# appears here and not there can never be observed, and one that appears there
# and not here is handled by `OFF_LADDER` below.
LADDER: Tuple[str, ...] = (
    "not_started",
    "excavation_foundation",
    "structural_frame",
    "walls_masonry",
    "roofing_slab",
    "plastering_finishing",
    "complete",
)

# Observed values that are real answers but not positions on the ladder. See the
# module docstring for why each one is excluded rather than slotted in.
OFF_LADDER: Tuple[str, ...] = ("renovation", "indeterminate")

STAGE_COUNT = len(LADDER)

_INDEX: Dict[str, int] = {stage: position for position, stage in enumerate(LADDER)}


def is_ladder_stage(stage: Optional[str]) -> bool:
    """True only for a value with a position in the sequence of works."""
    return bool(stage) and stage in _INDEX


def stage_index(stage: Optional[str]) -> Optional[int]:
    """Where one stage sits, 0 for `not_started`; None when it sits nowhere.

    None for `renovation`, for `indeterminate`, for a null stage and for
    anything off-enum -- four different reasons, all of which mean the same
    thing to a caller trying to order it.
    """
    if not stage:
        return None
    return _INDEX.get(str(stage).strip().lower())


def stage_label(stage: Optional[str]) -> str:
    """`roofing_slab` -> `roofing slab`, for a heading or a chart axis."""
    return str(stage).replace("_", " ") if stage else ""


def later_stage(left: Optional[str], right: Optional[str]) -> Optional[str]:
    """Whichever of two stages is further along, ignoring off-ladder values.

    The tie-break behind every consolidated reading in
    `app/core/site_progress.py`: when two stages carry the same weight, the more
    advanced one wins. A site whose photographs show both walls and a slab being
    poured is at the slab -- the walls are still visible because they are still
    there, not because the work went back to them.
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

    def __init__(self, raw: str = ""):
        self.raw = str(raw or "").strip()
        self.percentages: Dict[str, float] = {}
        self.problems: List[str] = []
        self._parse()

    def _parse(self) -> None:
        if not self.raw:
            return
        for clause in self.raw.split(","):
            if not clause.strip():
                continue
            name, _, value = clause.partition("=")
            stage = name.strip().lower()
            if not is_ladder_stage(stage):
                self.problems.append(
                    f"{name.strip()!r} is not a stage on the ladder; "
                    f"expected one of {', '.join(LADDER)}"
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
            (stage, self.percentages[stage]) for stage in LADDER if stage in self.percentages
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
        return "stage_completion_pct" if self.configured else "unconfigured"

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
        return [
            {
                "stage": stage,
                "label": stage_label(stage),
                "index": position,
                "completion_pct": self.percentages.get(stage),
            }
            for position, stage in enumerate(LADDER)
        ]


_model: Optional[CompletionModel] = None


def completion_model() -> CompletionModel:
    """The parsed completion model, built once per process."""
    global _model
    if _model is None:
        from app.config import get_settings

        _model = CompletionModel(getattr(get_settings(), "stage_completion_pct", ""))
    return _model


def reset_completion_model() -> None:
    """Drop the cached model. Used by tests and on config change."""
    global _model
    _model = None
