"""How much TMT a site still needs, from what the photographs show it has built.

The IHB project creation gives two numbers -- the plot area and how many floors
are planned -- and those fix the whole steel requirement. What the photographs
add is WHERE the build has got to, and the difference between the two is what a
dealer actually wants to know: how much of the requirement is still to come.

**The rates are read off the specification, not invented.** The worked example
is a 1,000 sq ft plot with 4 floors totalling 12.25 MT, and its milestone table
fixes every rate exactly:

    Column Stage and Floor (1)          2.5 MT used
    Roof Slab of Floor (1)              4.0 MT used
    ... and Column at First floor       5.25 MT used
    Roof Slab of Floor (2)              6.75 MT used
    ... and Column at Second floor      8.0 MT used
    Roof Slab of Floor (3)              9.5 MT used
    ... and Column at third floor      10.75 MT used
    Roof Slab of Floor (4)             12.25 MT used

Differencing those gives, per 1,000 sq ft of plot:

    foundation and the ground floor's columns   2.50 MT
    any one roof slab                           1.50 MT
    any one upper floor's columns               1.25 MT

which reproduces the stated per-floor split (ground 4 MT = 2.5 + 1.5; each upper
floor 2.75 MT = 1.25 + 1.5) and the stated total (4.0 + 2.75 x 3 = 12.25). Every
figure in the specification is recovered to the last 0.05 MT, so these three
constants ARE the specification rather than a fit to it.

**The percentages here are exact, and the specification's are rounded.** The
table quotes 80% balance where 2.5 of 12.25 MT is spent, which is 79.6%; 67.5%
where the exact figure is 67.3%; 57.5% against 57.1%. Each is the exact value
rounded to the nearest 2.5 points. This module reports the exact percentage, so
a reader comparing the two will see differences of up to half a point and they
are not an error in either.

**A stage is not a percentage of completion, and this does not make it one.**
`stage_model` refuses to turn a rung into a completion figure and it is right to:
the rung says what is visible. What this module produces is a STEEL figure keyed
to a milestone -- "the columns of the second floor are up, so the slab above them
is what comes next" -- which is a statement about materials, not about progress.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

__all__ = [
    "COLUMNS_PER_UPPER_FLOOR",
    "FOUNDATION_AND_GROUND_COLUMNS",
    "GROUP_COLUMN",
    "GROUP_DONE",
    "GROUP_FOUNDATION",
    "GROUP_ROOF",
    "ROOF_SLAB",
    "Forecast",
    "forecast",
    "group_of",
    "plan",
    "total_required",
]

# MT per 1,000 sq ft of PLOT area. See the module docstring for the arithmetic
# that recovers each one from the specification's milestone table.
FOUNDATION_AND_GROUND_COLUMNS = 2.50
ROOF_SLAB = 1.50
COLUMNS_PER_UPPER_FLOOR = 1.25

# What one upper floor costs in full: its columns and the slab over them.
PER_UPPER_FLOOR = COLUMNS_PER_UPPER_FLOOR + ROOF_SLAB          # 2.75
# What the ground floor costs in full: the foundation, its columns, its slab.
PER_GROUND_FLOOR = FOUNDATION_AND_GROUND_COLUMNS + ROOF_SLAB   # 4.00

# The three stage groups the specification names, and a fourth for a structure
# that has no steel left to buy.
#
#   foundation  plain land, excavation on land
#   column      plinth beam, masonry wall on ground, open column,
#               masonry wall with column, column with beam
#   roof        roof casted of any floor, roof shuttering
#
# The rungs this service reads are mapped onto them in `group_of`. `done` is not
# in the specification because the specification stops at the last roof slab --
# once that is cast the structural steel is spent, and a site in finishing has
# nothing further to order.
GROUP_FOUNDATION = "foundation"
GROUP_COLUMN = "column"
GROUP_ROOF = "roof"
GROUP_DONE = "done"

# The rungs of `stage_model.LADDER`, against the specification's three groups.
#
# `not_started` belongs with foundation rather than in a group of its own: the
# specification's first group is "Plain land, Excavation on Land", and this
# service's `not_started` is defined as a cleared or marked-out plot with no work
# in it -- which is plain land, and carries the same requirement.
_GROUPS = {
    "not_started": GROUP_FOUNDATION,
    "excavation_foundation": GROUP_FOUNDATION,
    "plinth": GROUP_COLUMN,
    "structural_frame": GROUP_COLUMN,
    "slab_cast": GROUP_ROOF,
    "plaster_finishing": GROUP_DONE,
    "complete": GROUP_DONE,
    # `renovation` is work on a building that already stands and `indeterminate`
    # is the model saying it cannot tell. Neither carries a requirement, and both
    # are absent so `group_of` returns None and no figure is produced.
}


# The two real answers that carry no requirement, apart from a rung nobody
# recognises. Kept distinct because the SENTENCE differs: `renovation` means
# there is genuinely nothing to order, while an unrecognised rung means this
# module cannot tell -- and one of those is a data repair.
OFF_LADDER = ("renovation", "indeterminate")


def group_of(stage: Optional[str]) -> Optional[str]:
    """Which of the specification's groups a rung belongs to, or None.

    None means no figure can be produced from this reading -- not that the
    requirement is zero. `renovation`, `indeterminate` and an unrecognised rung
    all land here, and a screen must say nothing rather than say 100%.

    Read off the stage rows; `_GROUPS` above is their seed. A stage added at
    runtime with no group of its own takes the group of the rung below it.
    """
    from app.core.stage_ladder import current

    return current().tmt_group(stage)


def total_required(area_sqft: float, floors: int) -> float:
    """The whole structural requirement in MT, for a plot and a floor count.

    `floors` counts the ground floor, exactly as `floors_estimated` does
    throughout this service, so a G+3 house is 4.
    """
    if not area_sqft or area_sqft <= 0 or not floors or floors <= 0:
        return 0.0
    per_1000 = PER_GROUND_FLOOR + PER_UPPER_FLOOR * (floors - 1)
    return round(per_1000 * (float(area_sqft) / 1000.0), 4)


def _used_at_columns(floor: int) -> float:
    """MT per 1,000 sq ft consumed once floor `floor`'s columns are up.

    `floor` is 0-based, so 0 is the ground floor. Recovers the specification's
    2.5 / 5.25 / 8.0 / 10.75 exactly.
    """
    return FOUNDATION_AND_GROUND_COLUMNS + PER_UPPER_FLOOR * max(0, floor)


def _used_at_slab(floor: int) -> float:
    """MT per 1,000 sq ft consumed once floor `floor`'s roof slab is cast.

    Recovers 4.0 / 6.75 / 9.5 / 12.25 exactly.
    """
    return PER_GROUND_FLOOR + PER_UPPER_FLOOR * max(0, floor)


def plan(area_sqft: float, floors: int) -> List[Dict[str, Any]]:
    """Every milestone for a site, in build order, with the cumulative MT.

    The specification's table, generated rather than typed: foundation, then for
    each floor its columns and then its roof slab. Returned so a screen can show
    where a reading sits in the sequence instead of only its own number.
    """
    if not area_sqft or area_sqft <= 0 or not floors or floors <= 0:
        return []
    scale = float(area_sqft) / 1000.0
    total = total_required(area_sqft, floors)
    out: List[Dict[str, Any]] = [{
        "key": "foundation",
        "label": "Excavation / foundation",
        "floor": None,
        "used_mt": 0.0,
        "balance_mt": round(total, 4),
        "balance_pct": 100.0,
    }]
    for floor in range(int(floors)):
        for kind, used_per_1000 in (
            ("columns", _used_at_columns(floor)),
            ("slab", _used_at_slab(floor)),
        ):
            used = round(used_per_1000 * scale, 4)
            balance = round(max(0.0, total - used), 4)
            out.append({
                "key": f"{kind}-{floor}",
                "label": (
                    f"Columns at {_floor_word(floor)}"
                    if kind == "columns"
                    else f"Roof slab of {_floor_word(floor)}"
                ),
                "floor": floor,
                "used_mt": used,
                "balance_mt": balance,
                "balance_pct": round((balance / total) * 100.0, 1) if total else 0.0,
            })
    return out


def _floor_word(floor: Optional[int]) -> str:
    """`Floor (1)` for the ground floor, as the specification numbers them."""
    if floor is None:
        return "the building"
    return f"Floor ({int(floor) + 1})"


@dataclass
class Forecast:
    """What one reading implies about the steel still to come.

    `known` is False when no figure can be produced -- no plot area, no floor
    count, or a rung that carries no requirement. The reason is in `why`, and a
    screen must show that sentence rather than a zero: "nothing left to order"
    and "we cannot tell" are different statements to put in front of a dealer.
    """

    known: bool = False
    why: str = ""
    area_sqft: Optional[float] = None
    floors: Optional[int] = None
    group: Optional[str] = None
    milestone: str = ""
    total_mt: float = 0.0
    used_mt: float = 0.0
    balance_mt: float = 0.0
    balance_pct: float = 0.0
    # What to order next, and how much of it. `next_mt` is the named line only --
    # the slab, or the foundation-and-columns -- not the whole balance.
    next_label: str = ""
    next_mt: float = 0.0
    # The fuller figure where the next slab needs columns under it first, so a
    # dealer is not quoted 1.5 MT for work that actually needs 2.75.
    next_stage_mt: float = 0.0
    per_floor: List[Dict[str, Any]] = field(default_factory=list)
    milestones: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "known": self.known,
            "why": self.why,
            "area_sqft": self.area_sqft,
            "floors": self.floors,
            "group": self.group,
            "milestone": self.milestone,
            "total_mt": self.total_mt,
            "used_mt": self.used_mt,
            "balance_mt": self.balance_mt,
            "balance_pct": self.balance_pct,
            "next_label": self.next_label,
            "next_mt": self.next_mt,
            "next_stage_mt": self.next_stage_mt,
            "per_floor": list(self.per_floor),
            "milestones": list(self.milestones),
        }


def forecast(
    *,
    area_sqft: Optional[float],
    floors: Optional[int],
    stage: Optional[str],
    floor: Optional[int] = None,
) -> Forecast:
    """The requirement outstanding for one reading.

    `floor` is the topmost floor the photographs show work on, 0-based, exactly
    as `headline_floor` is. It is what turns a rung into a milestone: the same
    `slab_cast` means 4 MT spent on the ground floor and 9.5 MT spent on the
    third, and a forecast that ignored it would quote the same figure for both.

    With no floor the reading is placed at the ground floor and `why` says so.
    That is deliberate rather than a refusal: `not_started` and
    `excavation_foundation` legitimately have no floor, and for them the ground
    floor is the right answer.
    """
    group = group_of(stage)
    if group is None:
        from app.core.stage_ladder import ROLE_RENOVATION, current

        ladder = current()
        rung = str(stage or "").strip().lower()
        if not rung:
            why = "The photograph has no stage reading, so there is no milestone to price."
        elif rung in ladder.off_names():
            why = (
                "Renovation is work on a building that already stands and indeterminate means "
                "the photographs did not say, so neither carries a structural steel "
                "requirement."
                if rung == ladder.role_name(ROLE_RENOVATION)
                else "The photographs did not say what stage the site is at, so no requirement "
                     "can be worked out."
            )
        else:
            # A rung that is not on the ladder in force -- `walls_masonry`, read
            # before the ladder was renamed, or a stage deleted since. Saying
            # "renovation carries no requirement" about it was simply wrong.
            why = (
                f"`{stage}` is not on the current ladder, so it maps to no requirement group. "
                f"It was read under a ladder that has since changed."
            )
        return Forecast(why=why, group=None)
    area = float(area_sqft or 0)
    count = int(floors or 0)
    if area <= 0 or count <= 0:
        missing = []
        if area <= 0:
            missing.append("the plot area")
        if count <= 0:
            missing.append("the planned floor count")
        return Forecast(
            why=(
                f"The CRM project does not give {' or '.join(missing)}, so the requirement "
                f"cannot be worked out. Both come from the IHB project creation."
            ),
            group=group,
            area_sqft=area or None,
            floors=count or None,
        )

    scale = area / 1000.0
    total = total_required(area, count)
    # A build past its planned floors still gets a figure against the plan: the
    # plan is what was ordered against, and `beyond_estimate` elsewhere is what
    # says the build has outgrown it.
    at = min(max(0, int(floor or 0)), count - 1)
    top = count - 1

    if group == GROUP_FOUNDATION:
        used = 0.0
        milestone = "Excavation / foundation"
        next_label = "Foundation TMT and column TMT"
        next_mt = round(FOUNDATION_AND_GROUND_COLUMNS * scale, 4)
        next_stage = next_mt
    elif group == GROUP_COLUMN:
        used = round(_used_at_columns(at) * scale, 4)
        milestone = f"Columns at {_floor_word(at)}"
        next_label = f"Roof slab TMT for {_floor_word(at)}"
        next_mt = round(ROOF_SLAB * scale, 4)
        next_stage = next_mt
    elif group == GROUP_ROOF:
        used = round(_used_at_slab(at) * scale, 4)
        milestone = f"Roof slab of {_floor_word(at)}"
        if at >= top:
            next_label = "Nothing -- the topmost planned slab is cast"
            next_mt = 0.0
            next_stage = 0.0
        else:
            next_label = f"Next roof slab TMT, for {_floor_word(at + 1)}"
            next_mt = round(ROOF_SLAB * scale, 4)
            # The slab above the next floor cannot be cast before that floor's
            # columns are, so the fuller order is both.
            next_stage = round((COLUMNS_PER_UPPER_FLOOR + ROOF_SLAB) * scale, 4)
    else:  # GROUP_DONE
        used = total
        milestone = "Structure finished"
        next_label = "Nothing -- the structural steel is spent"
        next_mt = 0.0
        next_stage = 0.0

    balance = round(max(0.0, total - used), 4)
    per_floor = [
        {
            "floor": index,
            "label": _floor_word(index),
            "required_mt": round(
                (PER_GROUND_FLOOR if index == 0 else PER_UPPER_FLOOR) * scale, 4
            ),
        }
        for index in range(count)
    ]
    return Forecast(
        known=True,
        why="",
        area_sqft=area,
        floors=count,
        group=group,
        milestone=milestone,
        total_mt=total,
        used_mt=used,
        balance_mt=balance,
        balance_pct=round((balance / total) * 100.0, 1) if total else 0.0,
        next_label=next_label,
        next_mt=next_mt,
        next_stage_mt=next_stage,
        per_floor=per_floor,
        milestones=plan(area, count),
    )
