"""The constants a quantity take-off multiplies by, and where each one came from.

Every number in this file is **an assumption, not a measurement**, and every one
of them carries the source it came from in the same structure as its value. That
pairing is the whole design: a report that prints "Cement: 184 bags" without
saying it assumed a 1:1.5:3 nominal mix and a 1.54 dry-volume factor cannot be
checked, argued with, or corrected when the specification turns out to say M25.

**Why these ship populated, when `STAGE_COMPLETION_PCT` ships empty.**
`app/core/stage_model.py` refuses to invent a completion percentage because
"a slab means 72% done" is a commercial judgement nobody has made, and a number
invented there would be indistinguishable in a report from one a quantity
surveyor gave. The constants here are a different kind of thing: the nominal mix
proportions are IS 456's own table, the dry-volume factor and the brick modular
size are IS 10262 and IS 1077, and a cement bag is 50 kg by law. They are
published, citable and standard. So they ship with values -- and every one still
names its source, and every one is overridable, because "standard" is not the
same as "what this project specified".

**What is genuinely soft, and marked so.** The steel ratios are the weak link
and they are labelled `indicative` rather than `standard`: kg of reinforcement
per cubic metre varies with span, load and design, and 80 to 220 kg/m3 is a
range of typical practice, not a rule. Anything computed from them is reported
at low confidence and the report says the number needs a bar bending schedule.
That is the same refusal made elsewhere in this service, applied to the one
quantity in a take-off most likely to be wrong by a factor.

**Overriding.** `TAKEOFF_RATES` is a JSON object of `{"key": value}` merged over
the defaults at load. A key that is not a known rate is reported as a problem
and ignored rather than silently accepted, because a typo in a rate name is a
rate that stayed at its default while somebody believed it had changed.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "MIX_RATIOS",
    "Rate",
    "RateBook",
    "STANDARD",
    "INDICATIVE",
    "CONVENTION",
    "rate_book",
    "reset_rate_book",
]


# How much weight a number carries, which decides the confidence band the report
# files anything derived from it under.
STANDARD = "standard"      # from a published code or a legal definition
CONVENTION = "convention"  # ordinary trade practice, uncontroversial, still an assumption
INDICATIVE = "indicative"  # a typical value from a real range; needs design to confirm


@dataclass(frozen=True)
class Rate:
    """One constant, its unit, its weight and the source it came from."""

    key: str
    value: float
    unit: str
    weight: str
    basis: str

    @property
    def cited(self) -> str:
        """`1.54 (IS 10262: dry volume ...)`, for a report line."""
        return f"{self.value:g} {self.unit} ({self.basis})"


def _rate(key, value, unit, weight, basis) -> Rate:
    return Rate(key=key, value=value, unit=unit, weight=weight, basis=basis)


# Nominal mix proportions, cement : sand : coarse aggregate, by volume. IS 456
# Table 9. Held apart from the flat rates because a mix is three numbers that
# only mean anything together.
MIX_RATIOS: Dict[str, Tuple[float, float, float]] = {
    "M5": (1.0, 5.0, 10.0),
    "M7.5": (1.0, 4.0, 8.0),
    "M10": (1.0, 3.0, 6.0),
    "M15": (1.0, 2.0, 4.0),
    "M20": (1.0, 1.5, 3.0),
    # M25 and above are design mixes in IS 456, not nominal ones. The 1:1:2
    # below is the proportion trade practice uses when a drawing says M25 and
    # nothing else; it is not a code-specified nominal mix, and the weight says so.
    "M25": (1.0, 1.0, 2.0),
}

# Mortar proportions, cement : sand, by volume.
MORTAR_RATIOS: Dict[str, Tuple[float, float]] = {
    "1:3": (1.0, 3.0),
    "1:4": (1.0, 4.0),
    "1:5": (1.0, 5.0),
    "1:6": (1.0, 6.0),
}


_DEFAULTS: Tuple[Rate, ...] = (
    # --- materials, by definition or by code --------------------------------
    _rate("cement_bag_kg", 50.0, "kg/bag", STANDARD,
          "one bag of cement is 50 kg, IS 269"),
    _rate("cement_density", 1440.0, "kg/m3", STANDARD,
          "loose bulk density of OPC, IS 269 -- one 50 kg bag is 0.0347 m3"),
    _rate("concrete_dry_factor", 1.54, "ratio", STANDARD,
          "IS 10262: dry material volume per unit of wet concrete, mid of 1.52-1.57"),
    _rate("mortar_dry_factor", 1.33, "ratio", CONVENTION,
          "dry mortar volume per unit of wet mortar, trade practice 1.30-1.35"),
    _rate("sand_density", 1600.0, "kg/m3", CONVENTION,
          "bulk density of dry river sand, 1550-1650 in practice"),
    _rate("aggregate_density", 1500.0, "kg/m3", CONVENTION,
          "bulk density of 20 mm crushed coarse aggregate, 1450-1550 in practice"),
    _rate("steel_density", 7850.0, "kg/m3", STANDARD,
          "density of structural steel"),

    # --- masonry --------------------------------------------------------------
    _rate("brick_length_mm", 190.0, "mm", STANDARD, "IS 1077 modular brick, 190x90x90"),
    _rate("brick_width_mm", 90.0, "mm", STANDARD, "IS 1077 modular brick"),
    _rate("brick_height_mm", 90.0, "mm", STANDARD, "IS 1077 modular brick"),
    _rate("mortar_joint_mm", 10.0, "mm", CONVENTION,
          "nominal bed and perpend joint, giving a 200x100x100 laid module"),
    # Derived from the two rates above rather than quoted independently, so the
    # brick count and the mortar volume cannot contradict each other: 500
    # modular bricks at 0.19x0.09x0.09 occupy 0.77 m3 of a cubic metre of
    # brickwork, and the balance is mortar.
    _rate("masonry_mortar_fraction", 0.23, "ratio", CONVENTION,
          "1 m3 brickwork = 500 modular bricks at 0.19x0.09x0.09 = 0.77 m3 net, "
          "balance mortar"),

    # --- assumed geometry, used ONLY where the drawing states none ------------
    #
    # Each of these fills a hole in the sheet. Anything computed from one is
    # reported as derived, never as measured, and the report names the
    # assumption on the same line as the number.
    _rate("slab_thickness_mm", 125.0, "mm", CONVENTION,
          "assumed RCC slab for a residential span; typical 100-150"),
    _rate("floor_height_m", 3.0, "m", CONVENTION,
          "assumed floor-to-floor height where no section dimensions one"),
    _rate("wall_thickness_external_mm", 230.0, "mm", CONVENTION,
          "assumed one-brick external wall"),
    _rate("wall_thickness_internal_mm", 115.0, "mm", CONVENTION,
          "assumed half-brick internal partition"),
    _rate("plinth_beam_depth_mm", 300.0, "mm", CONVENTION, "assumed plinth beam depth"),
    # Back-calculated from ordinary low-rise sections rather than picked, so the
    # numbers can be argued with: a 230x300 column on a 3 m storey at one column
    # per 20 m2 is 0.021 m3/m2; a 230x450 beam running about 0.9 m per m2 of
    # floor is 0.065; an isolated footing of 1.5x1.5x0.45 at the same spacing is
    # 0.08 over the ground floor. Together they put a two-storey frame at about
    # 0.25 m3 of RCC per m2, which is the low end of the usual 0.25-0.35.
    _rate("column_share_of_area", 0.022, "m3/m2", INDICATIVE,
          "column concrete per m2 of built-up area: 230x300 at one per 20 m2 over a 3 m "
          "storey. Needs the structural plan to replace"),
    _rate("beam_share_of_area", 0.065, "m3/m2", INDICATIVE,
          "beam concrete per m2 of built-up area: 230x450 running about 0.9 m per m2 of "
          "floor. Needs the structural plan to replace"),
    _rate("footing_share_of_area", 0.080, "m3/m2", INDICATIVE,
          "foundation concrete per m2 of GROUND floor: isolated footings of about "
          "1.5x1.5x0.45 at one per 20 m2. Needs the foundation design and a soil report"),
    # Lean concrete is not the structural grade, and billing it as one overstates
    # the cement by a third of a bag per cubic metre.
    _rate("pcc_grade_parts", 10.0, "parts sand+aggregate", CONVENTION,
          "PCC is taken as M10 (1:3:6), not the structural grade"),
    _rate("pcc_thickness_mm", 100.0, "mm", CONVENTION,
          "assumed lean concrete bed under floors and footings"),
    # The last resort for a built-up area, used only when the sheet states
    # neither an area nor an overall dimension. Reported as derived every time
    # it fires, because it is a rule of thumb standing in for a measurement.
    _rate("carpet_to_builtup_ratio", 0.70, "ratio", CONVENTION,
          "carpet area as a share of built-up area; walls, and the usual 0.65-0.75"),
    _rate("dado_height_m", 2.1, "m", CONVENTION,
          "wall tiling height in a toilet or over a kitchen counter"),

    # --- reinforcement: the softest numbers here, and labelled so -------------
    _rate("steel_kg_per_m3_slab", 80.0, "kg/m3", INDICATIVE,
          "typical slab reinforcement, real range 70-100; needs a bar bending schedule"),
    _rate("steel_kg_per_m3_beam", 160.0, "kg/m3", INDICATIVE,
          "typical beam reinforcement, real range 140-200; needs a bar bending schedule"),
    _rate("steel_kg_per_m3_column", 220.0, "kg/m3", INDICATIVE,
          "typical column reinforcement, real range 180-250; needs a bar bending schedule"),
    _rate("steel_kg_per_m3_footing", 80.0, "kg/m3", INDICATIVE,
          "typical footing reinforcement, real range 60-100; needs the foundation design"),

    # --- finishes -------------------------------------------------------------
    _rate("plaster_internal_mm", 12.0, "mm", CONVENTION, "internal plaster, 1:6 mortar"),
    _rate("plaster_external_mm", 15.0, "mm", CONVENTION, "external plaster, 1:6 mortar"),
    _rate("plaster_ceiling_mm", 6.0, "mm", CONVENTION, "ceiling plaster, 1:4 mortar"),
    _rate("floor_screed_mm", 40.0, "mm", CONVENTION, "bedding mortar under floor tiles"),
    _rate("paint_coverage_primer", 10.0, "m2/litre", CONVENTION,
          "one coat of primer on plaster"),
    _rate("paint_coverage_finish", 12.0, "m2/litre", CONVENTION,
          "one coat of emulsion; two coats assumed"),
    _rate("paint_coats", 2.0, "coats", CONVENTION, "primer plus two finish coats assumed"),
    _rate("waterproofing_share", 0.15, "ratio", CONVENTION,
          "share of floor area treated -- wet areas and the terrace"),

    # --- services, which a floor plan barely supports -------------------------
    _rate("electrical_points_per_sqm", 0.12, "points/m2", INDICATIVE,
          "switch, light and socket points per m2 for residential work"),
    _rate("conduit_m_per_point", 8.0, "m/point", INDICATIVE,
          "concealed PVC conduit run per electrical point"),
    _rate("wire_m_per_point", 22.0, "m/point", INDICATIVE,
          "copper wire, all runs, per electrical point"),
    _rate("plumbing_points_per_wet_room", 6.0, "points/room", INDICATIVE,
          "supply and waste points per toilet or kitchen"),
    _rate("plumbing_pipe_m_per_point", 6.0, "m/point", INDICATIVE,
          "CPVC and PVC pipe per plumbing point"),

    # --- wastage --------------------------------------------------------------
    #
    # Ordinary allowances. They are separated from the quantities themselves so
    # a project with its own figures changes one setting, not a formula.
    _rate("wastage_cement", 2.0, "%", CONVENTION, "bagged material, low handling loss"),
    _rate("wastage_sand", 10.0, "%", CONVENTION, "loose material, site handling loss"),
    _rate("wastage_aggregate", 10.0, "%", CONVENTION, "loose material, site handling loss"),
    _rate("wastage_bricks", 5.0, "%", CONVENTION, "breakage in handling and cutting"),
    _rate("wastage_steel", 3.0, "%", CONVENTION, "offcuts and laps beyond those detailed"),
    _rate("wastage_concrete", 3.0, "%", CONVENTION, "spillage and over-break"),
    _rate("wastage_tiles", 8.0, "%", CONVENTION, "cutting at edges and breakage"),
    _rate("wastage_paint", 5.0, "%", CONVENTION, "tray and roller loss"),
    _rate("wastage_plaster", 8.0, "%", CONVENTION, "droppings and rebound"),
    _rate("wastage_default", 5.0, "%", CONVENTION, "where no specific allowance is set"),
)

_DEFAULT_BY_KEY: Dict[str, Rate] = {rate.key: rate for rate in _DEFAULTS}


class RateBook:
    """The rate table for one process, defaults merged with any override.

    Reads like a mapping (`book["cement_bag_kg"]` gives the float) but keeps the
    whole `Rate` available (`book.rate(...)`) so a report line can print the
    number and its source together, which is the point of the class.
    """

    def __init__(self, raw: str = ""):
        self.raw = str(raw or "").strip()
        self.problems: List[str] = []
        self.overrides: Dict[str, float] = {}
        self._rates: Dict[str, Rate] = dict(_DEFAULT_BY_KEY)
        self._parse()

    def _parse(self) -> None:
        if not self.raw:
            return
        try:
            supplied = json.loads(self.raw)
        except ValueError as exc:
            self.problems.append(f"TAKEOFF_RATES is not valid JSON: {exc}")
            supplied = {}
        if not isinstance(supplied, dict):
            self.problems.append("TAKEOFF_RATES must be a JSON object of rate name to number")
            supplied = {}

        for key, value in supplied.items():
            if key not in _DEFAULT_BY_KEY:
                # Named rather than ignored quietly: a misspelt key is a rate
                # that stayed at its default while somebody believed otherwise.
                self.problems.append(f"{key!r} is not a known rate; it has been ignored")
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                self.problems.append(f"{key}: {value!r} is not a number")
                continue
            if number < 0:
                self.problems.append(f"{key}: {number:g} is negative")
                continue
            base = _DEFAULT_BY_KEY[key]
            self.overrides[key] = number
            self._rates[key] = Rate(
                key=key, value=number, unit=base.unit, weight=base.weight,
                basis=f"configured (default {base.value:g}: {base.basis})",
            )

        if self.problems:
            logger.warning(
                "TAKEOFF_RATES has %d problem(s): %s",
                len(self.problems), "; ".join(self.problems[:4]),
            )

    def rate(self, key: str) -> Rate:
        try:
            return self._rates[key]
        except KeyError:
            raise KeyError(
                f"{key!r} is not a take-off rate. Known rates: "
                f"{', '.join(sorted(_DEFAULT_BY_KEY))}"
            ) from None

    def __getitem__(self, key: str) -> float:
        return self.rate(key).value

    def wastage(self, material: str) -> Rate:
        """The wastage allowance for one material, falling back to the default.

        A fallback rather than a KeyError because a new quantity added to the
        take-off should produce a line with an honest generic allowance, not an
        exception in the middle of a report.
        """
        key = f"wastage_{material}"
        return self._rates.get(key) or self._rates["wastage_default"]

    def mix(self, grade: Optional[str]) -> Tuple[str, Tuple[float, float, float], str]:
        """The nominal proportions for a concrete grade, and how they were reached.

        An unrecognised or absent grade falls back to M20 and says so, because a
        drawing that does not state its grade is the common case and refusing to
        estimate over it would make the tool useless on exactly the sheets it
        exists for. The fallback is named in the returned basis and lands in the
        report next to the number.
        """
        name = (grade or "").strip().upper().replace(" ", "")
        if name in MIX_RATIOS:
            return name, MIX_RATIOS[name], f"{name} nominal mix, IS 456 Table 9"
        if name:
            return ("M20", MIX_RATIOS["M20"],
                    f"grade {grade!r} not recognised; assumed M20 nominal mix, IS 456 Table 9")
        return ("M20", MIX_RATIOS["M20"],
                "no grade stated on the drawing; assumed M20 nominal mix, IS 456 Table 9")

    def table(self) -> List[Dict[str, Any]]:
        """Every rate in force, for the assumptions section and its endpoint."""
        return [
            {
                "key": rate.key,
                "value": rate.value,
                "unit": rate.unit,
                "weight": rate.weight,
                "basis": rate.basis,
                "configured": rate.key in self.overrides,
            }
            for rate in sorted(self._rates.values(), key=lambda r: r.key)
        ]


_book: Optional[RateBook] = None


def rate_book() -> RateBook:
    """The rate book, built once per process."""
    global _book
    if _book is None:
        from app.config import get_settings

        _book = RateBook(getattr(get_settings(), "takeoff_rates", ""))
    return _book


def reset_rate_book() -> None:
    """Drop the cached book. Used by tests and on config change."""
    global _book
    _book = None
