"""The take-off itself: areas from a drawing reading, quantities from areas.

`app/core/takeoff_model.py` is the questionnaire -- what the model reads off the
sheet. `app/core/takeoff_rates.py` is the constants. This is the arithmetic
between them, and it is deliberately the only place where a multiplication
happens.

**Nothing here calls a model, and nothing here is stochastic.** Every function
is pure: a reading in, a table out, the same table every time. That is what
makes the estimate checkable -- a reviewer who disagrees with 184 bags of cement
can follow `method` back through the volume, the mix and the dry factor to the
room dimension it started from, and can change one rate and re-run it. A
quantity produced inside a language model has none of that, which is why the
prompt forbids it from computing one.

**Every quantity carries where it came from.** `confidence` is not a feeling:

  * `high`   -- the geometry was transcribed off printed dimensions, and only
                code-standard constants (a 50 kg bag, IS 456 proportions) were
                applied to it.
  * `medium` -- either the geometry was scaled rather than read, or the
                calculation used an ordinary trade convention such as a 125 mm
                slab or 12 mm plaster.
  * `low`    -- an `indicative` rate was used: the steel ratios, the column and
                beam shares, the services allowances. These are typical values
                from real ranges and they need the structural drawings, the bar
                bending schedule or the MEP layout to become real numbers.

The band is computed from the inputs, never asserted, so a rate promoted from
`indicative` to `configured` moves every quantity that depends on it without an
edit here.

**The reconciliation is a finding, not a formatting step.** The sum of the room
areas and the overall built-up area are two independent readings of one
building, and when they disagree by more than a wall's worth of thickness,
something on the sheet was misread. `Areas.reconciliation` says so in the
report rather than quietly preferring one of them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.takeoff_model import NOT_A_BOQ, is_estimable
from app.core.takeoff_rates import CONVENTION, INDICATIVE, STANDARD, RateBook, rate_book

__all__ = [
    "Areas",
    "Quantity",
    "RoomArea",
    "TakeOff",
    "compute_areas",
    "compute_quantities",
    "render_report",
    "take_off",
    "to_metres",
]

SQFT_PER_SQM = 10.763910416709722
METRES_PER_FOOT = 0.3048
METRES_PER_INCH = 0.0254

# How the reading's unit words convert. `unmarked` is absent on purpose: a
# number with no unit cannot be converted, and the take-off says so rather than
# assuming the commonest case.
_TO_METRES = {
    "metres": 1.0,
    "millimetres": 0.001,
    "feet": METRES_PER_FOOT,
    # A sheet dimensioned in feet and inches gives the model one number per
    # side, so it arrives as decimal feet. Treated as feet, and the difference
    # from a true feet-and-inches parse is under an inch on a typical room.
    "feet_inches": METRES_PER_FOOT,
    "inches": METRES_PER_INCH,
}

# Rooms whose names mean tiled walls and a floor that has to shed water. Matched
# on a substring of the lowercased label, because a plan writes "TOILET 1",
# "T-1", "COMMON BATH" and "KITCHEN / DINING" for the same three ideas.
_WET_WORDS = ("toilet", "bath", "wc", "w.c", "washroom", "kitchen", "utility", "wash")

# IS 456's M10 nominal mix. Named here rather than looked up by string, because
# the lean bed's grade is this module's decision -- the drawing states a grade
# for the structure and says nothing about the PCC under it.
_MIX_M10 = (1.0, 3.0, 6.0)

# Confidence follows the softest input that went into a number.
_BAND_BY_WEIGHT = {STANDARD: "high", CONVENTION: "medium", INDICATIVE: "low"}
_BAND_ORDER = ("high", "medium", "low")


def _weakest(bands: Sequence[str]) -> str:
    """The lowest confidence among several, which is the one that governs."""
    worst = "high"
    for band in bands:
        if _BAND_ORDER.index(band) > _BAND_ORDER.index(worst):
            worst = band
    return worst


def to_metres(value: Optional[float], units: Optional[str]) -> Optional[float]:
    """One length in the reading's own units, as metres. None when unconvertible.

    None for a missing value and None for `unmarked` alike, and the caller must
    not tell them apart: a number whose unit nobody wrote down is not a length,
    it is a digit, and guessing which unit it meant is how a 12-metre room
    becomes a 12-foot one.
    """
    if value is None or not units:
        return None
    factor = _TO_METRES.get(str(units).strip().lower())
    return None if factor is None else float(value) * factor


def _area_to_m2(value: Optional[float], units: Optional[str]) -> Optional[float]:
    if value is None or not units:
        return None
    unit = str(units).strip().lower()
    if unit == "sqm":
        return float(value)
    if unit == "sqft":
        return float(value) / SQFT_PER_SQM
    return None


def _sqft(area_m2: Optional[float]) -> Optional[float]:
    return None if area_m2 is None else area_m2 * SQFT_PER_SQM


# --- areas --------------------------------------------------------------------


@dataclass(frozen=True)
class RoomArea:
    """One space, measured or not, with the arithmetic that produced it."""

    name: str
    length_m: Optional[float]
    width_m: Optional[float]
    area_m2: Optional[float]
    source: str
    method: str
    wet: bool = False

    @property
    def area_sqft(self) -> Optional[float]:
        return _sqft(self.area_m2)

    @property
    def measured(self) -> bool:
        """Whether this area rests on a number printed on the drawing."""
        return self.source in ("dimension_string", "stated_area")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "length_m": _round(self.length_m, 3),
            "width_m": _round(self.width_m, 3),
            "area_m2": _round(self.area_m2, 2),
            "area_sqft": _round(self.area_sqft, 1),
            "source": self.source,
            "method": self.method,
            "wet_area": self.wet,
        }


@dataclass(frozen=True)
class Areas:
    """Every area the take-off needs, and how each was arrived at."""

    rooms: List[RoomArea]
    carpet_m2: Optional[float]
    builtup_m2: Optional[float]
    builtup_basis: str
    builtup_measured: bool
    storeys: int
    storeys_measured: bool
    floor_height_m: float
    floor_height_measured: bool
    reconciliation: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    @property
    def carpet_sqft(self) -> Optional[float]:
        return _sqft(self.carpet_m2)

    @property
    def builtup_sqft(self) -> Optional[float]:
        return _sqft(self.builtup_m2)

    @property
    def total_builtup_m2(self) -> Optional[float]:
        """All floors, which is what every quantity is actually computed on."""
        return None if self.builtup_m2 is None else self.builtup_m2 * self.storeys

    @property
    def wet_rooms(self) -> int:
        return sum(1 for room in self.rooms if room.wet)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rooms": [room.to_dict() for room in self.rooms],
            "carpet_m2": _round(self.carpet_m2, 2),
            "carpet_sqft": _round(self.carpet_sqft, 1),
            "builtup_m2": _round(self.builtup_m2, 2),
            "builtup_sqft": _round(self.builtup_sqft, 1),
            "builtup_basis": self.builtup_basis,
            "builtup_measured": self.builtup_measured,
            "total_builtup_m2": _round(self.total_builtup_m2, 2),
            "total_builtup_sqft": _round(_sqft(self.total_builtup_m2), 1),
            "storeys": self.storeys,
            "storeys_measured": self.storeys_measured,
            "floor_height_m": _round(self.floor_height_m, 2),
            "floor_height_measured": self.floor_height_measured,
            "wet_rooms": self.wet_rooms,
            "reconciliation": self.reconciliation,
            "notes": list(self.notes),
        }


def _is_wet(name: Optional[str]) -> bool:
    label = (name or "").strip().lower()
    return any(word in label for word in _WET_WORDS)


def compute_areas(reading: Dict[str, Any], rates: Optional[RateBook] = None) -> Areas:
    """Room areas, carpet area and built-up area from one drawing reading.

    The built-up area is taken from the first of four sources that yields
    anything, in falling order of how much it is worth, and `builtup_basis`
    records which one answered:

      1. an area printed on the sheet                      -- measured
      2. the overall external dimensions multiplied        -- measured
      3. the sum of the rooms, grossed up by the carpet
         ratio                                             -- derived
      4. nothing                                           -- no estimate

    Four and not three, because "no estimate" has to be reachable. A drawing
    with no dimensions anywhere gives a built-up area of None, every quantity
    below it is skipped, and the report says the sheet cannot be estimated from
    -- which is a more useful answer than a table of numbers standing on nothing.
    """
    rates = rates or rate_book()
    notes: List[str] = []

    rooms: List[RoomArea] = []
    for entry in reading.get("rooms") or []:
        name = entry.get("name") or "(unlabelled)"
        units = entry.get("units")
        length = to_metres(entry.get("length"), units)
        width = to_metres(entry.get("width"), units)
        stated = _area_to_m2(entry.get("area_stated"), entry.get("area_units"))
        source = entry.get("source") or "not_measurable"

        if length is not None and width is not None:
            area = length * width
            method = f"{length:.3f} m x {width:.3f} m"
        elif stated is not None:
            area, method = stated, f"area stated on the drawing: {stated:.2f} m2"
            source = "stated_area"
        else:
            area = None
            if entry.get("length") is not None and units in (None, "unmarked"):
                # The one failure worth naming per room: the numbers were read
                # and are unusable, which is a different problem from a room
                # that was never dimensioned.
                method = "dimensions read but the drawing states no units"
                notes.append(f"{name}: dimensions present but unitless, so no area was computed")
            else:
                method = "no dimension on the drawing"
            source = "not_measurable"

        rooms.append(RoomArea(
            name=name, length_m=length, width_m=width, area_m2=area,
            source=source, method=method, wet=_is_wet(name),
        ))

    measured_rooms = [room for room in rooms if room.area_m2 is not None]
    carpet = sum(room.area_m2 for room in measured_rooms) if measured_rooms else None

    # --- built-up area, best source first ---
    stated_builtup = _area_to_m2(
        reading.get("builtup_area_stated"), reading.get("builtup_area_units")
    )
    overall_length = to_metres(reading.get("overall_length"), reading.get("units_primary"))
    overall_width = to_metres(reading.get("overall_width"), reading.get("units_primary"))
    overall = (
        overall_length * overall_width
        if overall_length is not None and overall_width is not None else None
    )

    if stated_builtup is not None:
        builtup, measured = stated_builtup, True
        basis = f"stated on the drawing: {stated_builtup:.2f} m2 ({_sqft(stated_builtup):.0f} sq ft)"
    elif overall is not None:
        builtup, measured = overall, True
        basis = (
            f"overall external dimensions {overall_length:.3f} m x {overall_width:.3f} m "
            f"= {overall:.2f} m2"
        )
    elif carpet is not None:
        ratio = rates.rate("carpet_to_builtup_ratio")
        builtup, measured = carpet / ratio.value, False
        basis = (
            f"no area or overall dimension on the sheet; the {carpet:.2f} m2 of measured "
            f"rooms grossed up at {ratio.cited}"
        )
    else:
        builtup, measured, basis = None, False, "no area, no overall dimension, no measurable room"

    # --- reconciliation: two readings of one building, set against each other ---
    reconciliation = None
    if carpet is not None and builtup is not None and measured and builtup > 0:
        share = carpet / builtup
        if share > 1.0:
            reconciliation = (
                f"The rooms add to {carpet:.2f} m2 ({_sqft(carpet):.0f} sq ft), which is more "
                f"than the built-up area of {builtup:.2f} m2 ({_sqft(builtup):.0f} sq ft). One "
                f"of the two was misread -- a room dimension, the overall dimension, or a unit. "
                f"The quantities below use the built-up area."
            )
        elif share < 0.65:
            unmeasured = len(rooms) - len(measured_rooms)
            reconciliation = (
                f"The rooms add to {carpet:.2f} m2, {share * 100:.0f}% of the {builtup:.2f} m2 "
                f"built-up area. That is below the usual 65-75% carpet ratio, so either some "
                f"spaces on the plan carry no dimensions and were left out, or the overall "
                f"dimension covers more than this floor. {unmeasured} of {len(rooms)} rooms "
                f"could not be measured."
            )
        elif share <= 0.80:
            reconciliation = (
                f"The rooms add to {carpet:.2f} m2, {share * 100:.0f}% of the {builtup:.2f} m2 "
                f"built-up area, which is the ordinary 65-75% carpet ratio. The two readings agree."
            )
        else:
            reconciliation = (
                f"The rooms add to {carpet:.2f} m2, {share * 100:.0f}% of the {builtup:.2f} m2 "
                f"built-up area. That is above the usual 65-75% carpet ratio, which would leave "
                f"less room for walls than the stated thicknesses need. Check the overall "
                f"dimension and the room dimensions against each other."
            )

    storeys_read = reading.get("storeys")
    storeys = int(storeys_read) if storeys_read else 1
    if not storeys_read:
        notes.append("The drawing does not state a storey count; quantities are for one floor.")
    storeys = max(1, storeys)

    height_read = to_metres(reading.get("floor_height"), reading.get("units_primary"))
    if height_read:
        height, height_measured = height_read, True
    else:
        rate = rates.rate("floor_height_m")
        height, height_measured = rate.value, False
        notes.append(f"No floor height is dimensioned; assumed {rate.cited}.")

    if reading.get("legibility") == "partial":
        notes.append(
            "Parts of the sheet could not be read, so some spaces or dimensions may be missing "
            "from these areas."
        )
    for region in reading.get("unclear_regions") or []:
        notes.append(f"Unreadable on the sheet: {region}.")

    return Areas(
        rooms=rooms, carpet_m2=carpet, builtup_m2=builtup, builtup_basis=basis,
        builtup_measured=measured, storeys=storeys, storeys_measured=bool(storeys_read),
        floor_height_m=height, floor_height_measured=height_measured,
        reconciliation=reconciliation, notes=notes,
    )


# --- quantities ---------------------------------------------------------------


@dataclass(frozen=True)
class Quantity:
    """One row of the estimate, with the formula that produced it."""

    item: str
    quantity: float
    unit: str
    method: str
    wastage_pct: float
    basis: str
    confidence: str
    group: str = "general"

    @property
    def final_quantity(self) -> float:
        return self.quantity * (1.0 + self.wastage_pct / 100.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "item": self.item,
            "group": self.group,
            "quantity": _round(self.quantity, 2),
            "unit": self.unit,
            "wastage_pct": self.wastage_pct,
            "final_quantity": _round(self.final_quantity, 2),
            "method": self.method,
            "basis": self.basis,
            "confidence": self.confidence,
        }


class _Builder:
    """Accumulates the quantity rows for one drawing.

    A class rather than a long function because every quantity needs the same
    four things -- the areas, the rates, the geometry confidence and the running
    list -- and threading those through twenty helpers is how one of them ends up
    reading a different slab thickness from the others.
    """

    def __init__(self, reading: Dict[str, Any], areas: Areas, rates: RateBook):
        self.reading = reading
        self.areas = areas
        self.rates = rates
        self.rows: List[Quantity] = []
        # The geometry's own band, applied to everything: a quantity computed
        # from a grossed-up built-up area cannot be high confidence however
        # standard its constants are.
        self.geometry_band = "high" if areas.builtup_measured else "medium"
        self.total_builtup = areas.total_builtup_m2 or 0.0
        self.ground_builtup = areas.builtup_m2 or 0.0

    # -- helpers --------------------------------------------------------------

    def add(self, item, quantity, unit, method, *, material, basis, bands,
            group="general", wastage=None):
        """One row, with the wastage allowance its material carries.

        `wastage=0` is passed explicitly for the rows that are *surfaces* and
        counts rather than materials -- a paint area, a plaster area, a door
        count. An area does not grow by 8% because tiles break; the tiles do,
        and they have their own row. Inflating both is how the same allowance
        gets applied twice on the way to a purchase order.
        """
        if quantity is None or quantity <= 0:
            return
        allowance = self.rates.wastage(material).value if wastage is None else float(wastage)
        self.rows.append(Quantity(
            item=item, quantity=float(quantity), unit=unit, method=method,
            wastage_pct=allowance, basis=basis,
            confidence=_weakest([self.geometry_band, *bands]), group=group,
        ))

    def rate(self, key):
        return self.rates.rate(key)

    def band(self, *keys) -> List[str]:
        return [_BAND_BY_WEIGHT.get(self.rate(key).weight, "medium") for key in keys]

    # -- geometry the quantities stand on -------------------------------------

    def wall_lengths(self) -> Tuple[float, float, str]:
        """External and internal wall run, in metres, and how they were reached.

        External is the perimeter of the built-up rectangle. Internal is what is
        left of the room perimeters once the external run is taken out and the
        remainder halved, because every internal partition is counted twice --
        once by the room on each side of it.
        """
        length = to_metres(self.reading.get("overall_length"), self.reading.get("units_primary"))
        width = to_metres(self.reading.get("overall_width"), self.reading.get("units_primary"))
        if length and width:
            external = 2 * (length + width)
            how = f"perimeter of {length:.2f} m x {width:.2f} m = {external:.2f} m"
        elif self.ground_builtup > 0:
            # A square is the shape that minimises perimeter for an area, so
            # this understates a long thin plan. Named in the method line.
            side = math.sqrt(self.ground_builtup)
            external = 4 * side
            how = (
                f"no overall dimension; perimeter of an equivalent square of "
                f"{self.ground_builtup:.2f} m2 = {external:.2f} m"
            )
        else:
            return 0.0, 0.0, "no geometry for a wall run"

        room_perimeter = sum(
            2 * (room.length_m + room.width_m)
            for room in self.areas.rooms
            if room.length_m and room.width_m
        )
        internal = max(0.0, (room_perimeter - external) / 2.0)
        how += f"; internal = (room perimeters {room_perimeter:.2f} m - external) / 2 = {internal:.2f} m"
        return external, internal, how

    def wall_thicknesses(self) -> Tuple[float, bool, float, bool]:
        external = self.reading.get("wall_thickness_external")
        internal = self.reading.get("wall_thickness_internal")
        ext_measured, int_measured = external is not None, internal is not None
        if external is None:
            external = self.rate("wall_thickness_external_mm").value
        if internal is None:
            internal = self.rate("wall_thickness_internal_mm").value
        return external / 1000.0, ext_measured, internal / 1000.0, int_measured

    def openings_area(self) -> Tuple[float, int, int, str]:
        """Total opening area in m2, and the door and window counts behind it."""
        total, doors, windows = 0.0, 0, 0
        for opening in self.reading.get("openings") or []:
            quantity = int(opening.get("quantity") or 0)
            if opening.get("kind") == "door":
                doors += quantity
            elif opening.get("kind") in ("window", "ventilator"):
                windows += quantity
            width = to_metres(opening.get("width"), opening.get("units"))
            height = to_metres(opening.get("height"), opening.get("units"))
            if width and height:
                total += width * height * quantity
        if total > 0:
            return total, doors, windows, f"from the opening schedule: {total:.2f} m2"
        return 0.0, doors, windows, "no dimensioned openings on the sheet; no deduction made"

    # -- the estimate ----------------------------------------------------------

    def build(self) -> List[Quantity]:
        self.concrete_and_steel()
        self.masonry()
        self.plaster()
        self.flooring_and_tiles()
        self.paint()
        self.waterproofing()
        self.joinery()
        self.services()
        self.binders()
        return self.rows

    # Concrete is computed member by member and kept as volumes on the instance,
    # because both the steel and the cement depend on the split.
    def concrete_and_steel(self) -> None:
        if self.total_builtup <= 0:
            self.volumes = {}
            return

        slab_mm = self.reading.get("slab_thickness_stated")
        slab_measured = slab_mm is not None
        slab_rate = self.rate("slab_thickness_mm")
        slab_mm = slab_mm if slab_measured else slab_rate.value
        slab_basis = (
            f"slab thickness {slab_mm:g} mm stated on the drawing" if slab_measured
            else f"assumed slab thickness {slab_rate.cited}"
        )

        column_rate = self.rate("column_share_of_area")
        beam_rate = self.rate("beam_share_of_area")
        footing_rate = self.rate("footing_share_of_area")
        pcc_rate = self.rate("pcc_thickness_mm")

        self.volumes = {
            "slab": (
                self.total_builtup * slab_mm / 1000.0,
                f"{self.total_builtup:.2f} m2 x {slab_mm:g} mm",
                slab_basis,
                ["high" if slab_measured else _BAND_BY_WEIGHT[slab_rate.weight]],
            ),
            "beam": (
                self.total_builtup * beam_rate.value,
                f"{self.total_builtup:.2f} m2 x {beam_rate.value:g} m3/m2",
                f"beam concrete at {beam_rate.cited}",
                self.band("beam_share_of_area"),
            ),
            "column": (
                self.total_builtup * column_rate.value,
                f"{self.total_builtup:.2f} m2 x {column_rate.value:g} m3/m2",
                f"column concrete at {column_rate.cited}",
                self.band("column_share_of_area"),
            ),
            "footing": (
                self.ground_builtup * footing_rate.value,
                f"{self.ground_builtup:.2f} m2 (ground floor) x {footing_rate.value:g} m3/m2",
                f"foundation concrete at {footing_rate.cited}",
                self.band("footing_share_of_area"),
            ),
            "pcc": (
                self.ground_builtup * pcc_rate.value / 1000.0,
                f"{self.ground_builtup:.2f} m2 x {pcc_rate.value:g} mm",
                f"lean concrete bed at {pcc_rate.cited}",
                self.band("pcc_thickness_mm"),
            ),
        }

        labels = {
            "slab": "RCC slab concrete", "beam": "RCC beam concrete",
            "column": "RCC column concrete", "footing": "Foundation concrete",
            "pcc": "PCC (lean concrete) bed",
        }
        for member, (volume, method, basis, bands) in self.volumes.items():
            self.add(labels[member], volume, "m3", method, material="concrete",
                     basis=basis, bands=bands, group="concrete")

        # Reinforcement, member by member, because the ratio differs sharply and
        # one blended figure would hide that a column is three times a slab.
        for member in ("slab", "beam", "column", "footing"):
            volume = self.volumes[member][0]
            rate = self.rate(f"steel_kg_per_m3_{member}")
            self.add(
                f"Reinforcement steel -- {member}", volume * rate.value, "kg",
                f"{volume:.2f} m3 x {rate.value:g} kg/m3",
                material="steel",
                basis=f"{rate.cited}. NOT a bar bending schedule -- this is a typical ratio",
                bands=self.band(f"steel_kg_per_m3_{member}"), group="steel",
            )

    def masonry(self) -> None:
        external_run, internal_run, how = self.wall_lengths()
        if external_run <= 0:
            return
        ext_t, ext_measured, int_t, int_measured = self.wall_thicknesses()
        height = self.areas.floor_height_m
        storeys = self.areas.storeys

        gross = (external_run * ext_t + internal_run * int_t) * height * storeys
        deduction, _, _, deduction_how = self.openings_area()
        # Deducted at the external thickness: a door in a partition is the
        # smaller loss, and taking the larger of the two would overstate it.
        net = max(0.0, gross - deduction * ext_t)

        thickness_basis = (
            f"external {ext_t * 1000:g} mm ({'stated' if ext_measured else 'assumed'}), "
            f"internal {int_t * 1000:g} mm ({'stated' if int_measured else 'assumed'})"
        )
        bands = ["high" if ext_measured and int_measured else "medium",
                 "high" if self.areas.floor_height_measured else "medium"]

        self.add(
            "Brick masonry", net, "m3",
            f"({external_run:.2f} m x {ext_t:g} m + {internal_run:.2f} m x {int_t:g} m) "
            f"x {height:g} m x {storeys} storey(s) = {gross:.2f} m3, less {deduction * ext_t:.2f} m3 "
            f"of openings",
            material="bricks",
            basis=f"{how}. {thickness_basis}. Openings: {deduction_how}",
            bands=bands, group="masonry",
        )
        self.masonry_volume = net

        brick = (
            (self.rate("brick_length_mm").value + self.rate("mortar_joint_mm").value)
            * (self.rate("brick_width_mm").value + self.rate("mortar_joint_mm").value)
            * (self.rate("brick_height_mm").value + self.rate("mortar_joint_mm").value)
        ) / 1e9
        per_m3 = 1.0 / brick if brick else 0.0
        self.add(
            "Bricks", net * per_m3, "nos",
            f"{net:.2f} m3 / {brick:.6f} m3 laid module = {net * per_m3:.0f} bricks",
            material="bricks",
            basis=f"{self.rate('brick_length_mm').cited} plus a "
                  f"{self.rate('mortar_joint_mm').value:g} mm joint, giving {per_m3:.0f} per m3",
            bands=self.band("brick_length_mm", "mortar_joint_mm"), group="masonry",
        )

    def plaster(self) -> None:
        external_run, internal_run, _ = self.wall_lengths()
        if external_run <= 0:
            return
        height = self.areas.floor_height_m
        storeys = self.areas.storeys
        openings, _, _ = self.openings_area()[:3]

        # Both faces of every partition, plus the inner face of the external wall.
        internal_face = max(0.0, (2 * internal_run + external_run) * height * storeys - openings * 2)
        external_face = max(0.0, external_run * height * storeys - openings)
        ceiling = self.total_builtup

        for label, area, thickness_key, mix in (
            ("Internal plaster", internal_face, "plaster_internal_mm", "1:6"),
            ("External plaster", external_face, "plaster_external_mm", "1:6"),
            ("Ceiling plaster", ceiling, "plaster_ceiling_mm", "1:4"),
        ):
            rate = self.rate(thickness_key)
            self.add(
                label, area, "m2",
                f"{area:.2f} m2 of face at {rate.value:g} mm",
                material="plaster",
                basis=f"{rate.cited}, {mix} mortar. The mortar this consumes carries the "
                      f"wastage; the area itself does not",
                bands=self.band(thickness_key), group="plaster", wastage=0,
            )
        self.plaster_volume = sum(
            area * self.rate(key).value / 1000.0
            for area, key in (
                (internal_face, "plaster_internal_mm"),
                (external_face, "plaster_external_mm"),
                (ceiling, "plaster_ceiling_mm"),
            )
        )
        self.plaster_area = internal_face + external_face + ceiling

    def flooring_and_tiles(self) -> None:
        floor = self.areas.carpet_m2
        if floor is None:
            # Without a room schedule the floor area is the built-up area less
            # the walls, and the carpet ratio is the only handle on that.
            ratio = self.rate("carpet_to_builtup_ratio")
            floor = self.total_builtup * ratio.value
            floor_basis = f"no room schedule; built-up area x {ratio.cited}"
            floor_bands = self.band("carpet_to_builtup_ratio")
        else:
            floor = floor * self.areas.storeys
            floor_basis = "sum of the measured room areas, all floors"
            floor_bands = ["high"]

        self.add("Floor area", floor, "m2",
                 f"{floor:.2f} m2 of floor", material="tiles",
                 basis=f"{floor_basis}. The area itself, before any cutting allowance",
                 bands=floor_bands, group="finishes", wastage=0)
        # The tiles, as opposed to the floor they cover: this is the row that
        # carries the cutting and breakage allowance, and the one to order from.
        self.add("Floor tiles", floor, "m2",
                 f"{floor:.2f} m2 of floor to be tiled", material="tiles",
                 basis=floor_basis, bands=floor_bands, group="finishes")

        screed = self.rate("floor_screed_mm")
        self.add("Floor screed / bedding mortar", floor * screed.value / 1000.0, "m3",
                 f"{floor:.2f} m2 x {screed.value:g} mm", material="plaster",
                 basis=f"{screed.cited}, 1:4 mortar",
                 bands=self.band("floor_screed_mm"), group="finishes")
        self.screed_volume = floor * screed.value / 1000.0

        wet = [room for room in self.areas.rooms if room.wet and room.length_m and room.width_m]
        if wet:
            dado = self.rate("dado_height_m")
            area = sum(2 * (room.length_m + room.width_m) * dado.value for room in wet)
            self.add(
                "Wall tiling (dado)", area * self.areas.storeys, "m2",
                f"perimeter of {len(wet)} wet room(s) x {dado.value:g} m x "
                f"{self.areas.storeys} storey(s)",
                material="tiles", basis=f"{dado.cited}, tiling in toilets and kitchens",
                bands=self.band("dado_height_m"), group="finishes",
            )

    def paint(self) -> None:
        area = getattr(self, "plaster_area", 0.0)
        if area <= 0:
            return
        coats = self.rate("paint_coats")
        primer = self.rate("paint_coverage_primer")
        finish = self.rate("paint_coverage_finish")
        self.add("Paint area", area, "m2", f"{area:.2f} m2 of plastered face",
                 material="paint",
                 basis="every plastered surface, internal and external. The paint carries the "
                       "wastage; the wall does not grow",
                 bands=["high"], group="finishes", wastage=0)
        self.add("Primer", area / primer.value, "litre",
                 f"{area:.2f} m2 / {primer.value:g} m2 per litre", material="paint",
                 basis=f"one coat at {primer.cited}",
                 bands=self.band("paint_coverage_primer"), group="finishes")
        self.add("Emulsion paint", area * coats.value / finish.value, "litre",
                 f"{area:.2f} m2 x {coats.value:g} coats / {finish.value:g} m2 per litre",
                 material="paint", basis=f"{coats.cited} at {finish.cited}",
                 bands=self.band("paint_coverage_finish", "paint_coats"), group="finishes")

    def waterproofing(self) -> None:
        share = self.rate("waterproofing_share")
        area = self.total_builtup * share.value
        self.add("Waterproofing", area, "m2",
                 f"{self.total_builtup:.2f} m2 x {share.value:g}", material="default",
                 basis=f"{share.cited} -- wet areas and terrace. Needs the specification to firm up",
                 bands=self.band("waterproofing_share"), group="finishes")

    def joinery(self) -> None:
        _, doors, windows, _ = self.openings_area()
        if doors or windows:
            basis, bands = "counted off the drawing's opening schedule", ["high"]
        elif self.areas.rooms:
            # Named as a derivation, not a count. A plan whose openings could
            # not be read still has rooms, and one door per room with windows on
            # the dry ones is the ordinary first pass -- but it is arithmetic on
            # the room list, not something read off the sheet.
            doors = len(self.areas.rooms)
            windows = sum(1 for room in self.areas.rooms if not room.wet)
            basis = ("no opening schedule could be read; assumed one door per space and one "
                     "window per dry space")
            bands = ["low"]
        else:
            return
        # No wastage on a count: nobody orders 5.25 doors.
        self.add("Doors", doors, "nos", f"{doors} opening(s)", material="default",
                 basis=basis, bands=bands, group="joinery", wastage=0)
        self.add("Windows", windows, "nos", f"{windows} opening(s)", material="default",
                 basis=basis, bands=bands, group="joinery", wastage=0)

    def services(self) -> None:
        if self.total_builtup <= 0:
            return
        points_rate = self.rate("electrical_points_per_sqm")
        points = self.total_builtup * points_rate.value
        conduit = self.rate("conduit_m_per_point")
        wire = self.rate("wire_m_per_point")
        services_basis = (
            "no MEP drawing was read; this is an allowance per square metre and it is the "
            "first thing a services layout would replace"
        )
        self.add("Electrical points", points, "nos",
                 f"{self.total_builtup:.2f} m2 x {points_rate.value:g} points/m2",
                 material="default", basis=f"{points_rate.cited}. {services_basis}",
                 bands=self.band("electrical_points_per_sqm"), group="services", wastage=0)
        self.add("Electrical conduit", points * conduit.value, "m",
                 f"{points:.0f} points x {conduit.value:g} m", material="default",
                 basis=f"{conduit.cited}. {services_basis}",
                 bands=self.band("conduit_m_per_point"), group="services")
        self.add("Electrical wiring", points * wire.value, "m",
                 f"{points:.0f} points x {wire.value:g} m", material="default",
                 basis=f"{wire.cited}. {services_basis}",
                 bands=self.band("wire_m_per_point"), group="services")

        wet_rooms = self.areas.wet_rooms
        if not wet_rooms:
            return
        per_room = self.rate("plumbing_points_per_wet_room")
        pipe = self.rate("plumbing_pipe_m_per_point")
        plumbing_points = wet_rooms * per_room.value * self.areas.storeys
        self.add("Plumbing points", plumbing_points, "nos",
                 f"{wet_rooms} wet room(s) x {per_room.value:g} x {self.areas.storeys} storey(s)",
                 material="default", basis=f"{per_room.cited}. {services_basis}",
                 bands=self.band("plumbing_points_per_wet_room"), group="services", wastage=0)
        self.add("Plumbing pipe", plumbing_points * pipe.value, "m",
                 f"{plumbing_points:.0f} points x {pipe.value:g} m", material="default",
                 basis=f"{pipe.cited}. {services_basis}",
                 bands=self.band("plumbing_pipe_m_per_point"), group="services")

    def binders(self) -> None:
        """Cement, sand and aggregate, added last because they aggregate the rest.

        Every earlier quantity that consumes a binder contributes here, and the
        method line names each contribution -- concrete by its mix, masonry and
        plaster and screed by their mortars. A single blended figure would be
        impossible to check against a delivery note.
        """
        grade, (c_part, s_part, a_part), mix_basis = self.rates.mix(
            self.reading.get("concrete_grade_stated")
        )
        dry = self.rate("concrete_dry_factor")
        bag_kg = self.rate("cement_bag_kg")
        density = self.rate("cement_density")
        bag_m3 = bag_kg.value / density.value

        volumes = getattr(self, "volumes", {})
        cement_m3 = sand_m3 = aggregate_m3 = 0.0
        contributions: List[str] = []

        # The structural members take the drawing's grade. The lean bed does
        # not, and billing it at M20 would overstate the cement by a third of a
        # bag per cubic metre on the single largest volume of poor concrete in
        # the job.
        pours = [
            ("structural concrete",
             sum(volume for member, (volume, *_) in volumes.items() if member != "pcc"),
             (c_part, s_part, a_part), grade),
            ("PCC", volumes.get("pcc", (0.0,))[0], _MIX_M10, "M10"),
        ]
        for label, volume, (cp, sp, ap), name in pours:
            if volume <= 0:
                continue
            parts = cp + sp + ap
            wet = volume * dry.value
            cement_m3 += wet * cp / parts
            sand_m3 += wet * sp / parts
            aggregate_m3 += wet * ap / parts
            contributions.append(
                f"{label} {volume:.2f} m3 x {dry.value:g} dry factor at "
                f"{cp:g}:{sp:g}:{ap:g} ({name})"
            )

        mortar_dry = self.rate("mortar_dry_factor")
        mortar_jobs = (
            ("masonry", getattr(self, "masonry_volume", 0.0) * self.rate("masonry_mortar_fraction").value, 6.0),
            ("plaster", getattr(self, "plaster_volume", 0.0), 6.0),
            ("screed", getattr(self, "screed_volume", 0.0), 4.0),
        )
        for label, volume, sand_parts in mortar_jobs:
            if volume <= 0:
                continue
            dry_volume = volume * mortar_dry.value
            cement_m3 += dry_volume / (1 + sand_parts)
            sand_m3 += dry_volume * sand_parts / (1 + sand_parts)
            contributions.append(f"{label} mortar {volume:.2f} m3 at 1:{sand_parts:g}")

        if cement_m3 <= 0:
            return

        method = " + ".join(contributions)
        # Cement and sand come out of concrete AND mortar, so both dry factors
        # govern their band; aggregate comes only out of concrete, so only one does.
        binder_bands = self.band("concrete_dry_factor", "mortar_dry_factor")
        self.add("Cement", cement_m3 / bag_m3, "bags",
                 f"{cement_m3:.2f} m3 of cement / {bag_m3:.4f} m3 per bag",
                 material="cement",
                 basis=f"{mix_basis}; {dry.cited}; {bag_kg.cited} at {density.cited}. From {method}",
                 bands=binder_bands, group="binders")
        self.add("Cement (weight)", cement_m3 / bag_m3 * bag_kg.value, "kg",
                 f"bags x {bag_kg.value:g} kg", material="cement",
                 basis="the same cement, by weight -- not an additional quantity",
                 bands=binder_bands, group="binders")

        sand_density = self.rate("sand_density")
        aggregate_density = self.rate("aggregate_density")
        self.add("Sand", sand_m3, "m3", f"{sand_m3:.2f} m3 from {method}", material="sand",
                 basis=f"{mix_basis}; mortar sand included",
                 bands=binder_bands, group="binders")
        self.add("Sand (weight)", sand_m3 * sand_density.value, "kg",
                 f"{sand_m3:.2f} m3 x {sand_density.value:g} kg/m3", material="sand",
                 basis=f"the same sand, by weight -- not an additional quantity. "
                       f"{sand_density.cited}",
                 bands=[*binder_bands, *self.band("sand_density")], group="binders")
        if aggregate_m3 > 0:
            self.add("Coarse aggregate", aggregate_m3, "m3",
                     f"{aggregate_m3:.2f} m3, from concrete only -- mortar carries no aggregate",
                     material="aggregate", basis=mix_basis,
                     bands=self.band("concrete_dry_factor"), group="binders")
            self.add("Coarse aggregate (weight)", aggregate_m3 * aggregate_density.value, "kg",
                     f"{aggregate_m3:.2f} m3 x {aggregate_density.value:g} kg/m3",
                     material="aggregate",
                     basis=f"the same aggregate, by weight -- not an additional quantity. "
                           f"{aggregate_density.cited}",
                     bands=self.band("aggregate_density"), group="binders")


def compute_quantities(
    reading: Dict[str, Any], areas: Areas, rates: Optional[RateBook] = None
) -> List[Quantity]:
    """Every quantity the drawing supports, each with its formula and its band."""
    return _Builder(reading, areas, rates or rate_book()).build()


# --- the whole thing ----------------------------------------------------------


@dataclass(frozen=True)
class TakeOff:
    """One drawing, read and estimated."""

    reading: Dict[str, Any]
    areas: Areas
    quantities: List[Quantity]
    estimable: bool
    refusal: Optional[str] = None

    def totals(self) -> Dict[str, Any]:
        """The consolidated figures, summed from the rows rather than recomputed."""
        by_item = {row.item: row for row in self.quantities}

        def final(item: str) -> Optional[float]:
            row = by_item.get(item)
            return None if row is None else _round(row.final_quantity, 2)

        concrete = sum(row.final_quantity for row in self.quantities if row.group == "concrete")
        steel = sum(row.final_quantity for row in self.quantities if row.group == "steel")
        plaster = sum(
            row.final_quantity for row in self.quantities
            if row.group == "plaster" and row.unit == "m2"
        )
        return {
            "concrete_m3": _round(concrete, 2),
            "steel_kg": _round(steel, 1),
            "steel_tonnes": _round(steel / 1000.0, 3),
            "cement_bags": final("Cement"),
            "sand_m3": final("Sand"),
            "aggregate_m3": final("Coarse aggregate"),
            "bricks_nos": final("Bricks"),
            "masonry_m3": final("Brick masonry"),
            "plaster_area_m2": _round(plaster, 2),
            "plaster_area_sqft": _round(_sqft(plaster), 1),
            "flooring_area_m2": final("Floor area"),
            "flooring_area_sqft": _round(_sqft(final("Floor area")), 1),
            "floor_tiles_m2": final("Floor tiles"),
            "paint_area_m2": final("Paint area"),
            "paint_area_sqft": _round(_sqft(final("Paint area")), 1),
            "doors_nos": final("Doors"),
            "windows_nos": final("Windows"),
        }

    def by_confidence(self) -> Dict[str, List[str]]:
        bands: Dict[str, List[str]] = {"high": [], "medium": [], "low": []}
        for row in self.quantities:
            bands[row.confidence].append(row.item)
        return bands

    def to_dict(self) -> Dict[str, Any]:
        return {
            "estimable": self.estimable,
            "refusal": self.refusal,
            "not_a_boq": NOT_A_BOQ,
            "reading": self.reading,
            "areas": self.areas.to_dict(),
            "quantities": [row.to_dict() for row in self.quantities],
            "totals": self.totals() if self.estimable else {},
            "confidence": self.by_confidence(),
            "missing_for_boq": MISSING_FOR_BOQ,
        }


# What would actually have to arrive for any of this to become a bill of
# quantities. Written down rather than generated, because the list does not
# depend on the drawing -- it is the same list every time, and the honest thing
# is to print it every time.
MISSING_FOR_BOQ: Tuple[str, ...] = (
    "Structural drawings: column and beam schedules, slab panel layouts, member sizes.",
    "Reinforcement details: bar bending schedules, laps, covers, development lengths. "
    "Every steel figure above is a typical ratio until these arrive.",
    "Foundation design and a soil report: footing type, size and depth drive the "
    "excavation, the PCC and a large share of the concrete.",
    "Sections and elevations: floor heights, parapet and sill heights, sunshades, "
    "staircase geometry.",
    "Specifications: concrete grades per member, mortar mixes, plaster thicknesses, "
    "the flooring and tiling schedule, the paint system.",
    "Door and window schedule: sizes, materials, frames, ironmongery.",
    "MEP drawings: the electrical layout and the plumbing layout. The services "
    "figures above are per-square-metre allowances and nothing more.",
    "A site measurement, to confirm that what was built matches what was drawn.",
)


def take_off(reading: Dict[str, Any], rates: Optional[RateBook] = None) -> TakeOff:
    """One reading through the whole pipeline: areas, quantities, totals.

    A reading that cannot support an estimate comes back with `estimable` false,
    an empty quantity list and a `refusal` that says why. That is a first-class
    outcome and not an error: a photograph handed to this endpoint, or a plan
    with no dimensions anywhere, should produce a clear "this cannot be
    estimated from" rather than a table standing on nothing.
    """
    rates = rates or rate_book()
    areas = compute_areas(reading, rates)

    if not reading.get("is_drawing"):
        return TakeOff(
            reading=reading, areas=areas, quantities=[], estimable=False,
            refusal=(
                "This image is not a construction drawing, so there is nothing to measure. "
                "A quantity take-off needs a dimensioned plan; a photograph of a building "
                "does not carry dimensions and none has been estimated from it."
            ),
        )
    if reading.get("legibility") == "illegible":
        return TakeOff(
            reading=reading, areas=areas, quantities=[], estimable=False,
            refusal="The drawing could not be read well enough to take any dimension off it.",
        )
    if not is_estimable(reading) or areas.builtup_m2 is None:
        return TakeOff(
            reading=reading, areas=areas, quantities=[], estimable=False,
            refusal=(
                "The drawing carries no dimension, no stated area and no measurable room, so "
                "every quantity would rest on assumptions alone. Supply a dimensioned plan, or "
                "the built-up area, and this becomes an estimate."
            ),
        )

    return TakeOff(
        reading=reading, areas=areas,
        quantities=compute_quantities(reading, areas, rates), estimable=True,
    )


# --- the report ---------------------------------------------------------------


def _round(value: Optional[float], places: int) -> Optional[float]:
    return None if value is None else round(float(value), places)


def _n(value: Optional[float], places: int = 2) -> str:
    if value is None:
        return "--"
    return f"{value:,.{places}f}"


def render_report(takeoff: TakeOff, rates: Optional[RateBook] = None) -> str:
    """The eight-section estimate, as markdown, built from the structured result.

    Rendered here rather than asked of the model. A model asked for prose
    sections would be free to state a quantity the arithmetic never produced,
    and the sections would drift from the JSON that a screen reads. Both come
    off the same object, so they cannot disagree.
    """
    rates = rates or rate_book()
    reading, areas = takeoff.reading, takeoff.areas
    out: List[str] = []

    # A. Drawing interpretation
    out.append("## A. Drawing Interpretation\n")
    kind = str(reading.get("drawing_type") or "unknown").replace("_", " ")
    out.append(
        f"- **Type:** {kind} (confidence: {reading.get('drawing_confidence') or 'unstated'})\n"
        f"- **Is a drawing:** {'yes' if reading.get('is_drawing') else 'no'}\n"
        f"- **Legibility:** {reading.get('legibility') or 'unstated'}\n"
        f"- **Scale:** {reading.get('scale_text') or ('stated' if reading.get('scale_stated') else 'not stated on the sheet')}\n"
        f"- **Units:** {str(reading.get('units_primary') or 'unmarked').replace('_', ' ')}\n"
        f"- **Printed dimension strings:** {'present' if reading.get('dimension_strings_present') else 'none found'}\n"
    )
    if reading.get("title_block_text"):
        out.append(f"- **Title block:** {reading['title_block_text']}\n")
    if reading.get("summary"):
        out.append(f"\n{reading['summary']}\n")
    unclear = reading.get("unclear_regions") or []
    out.append("\n**Unclear or unreadable:** " + (
        "; ".join(unclear) if unclear else "nothing flagged -- the sheet read cleanly."
    ) + "\n")

    if not takeoff.estimable:
        out.append(f"\n> **No estimate produced.** {takeoff.refusal}\n")
        out.append(f"\n{NOT_A_BOQ}\n")
        out.append("\n## H. Missing Information Required for a Detailed BOQ\n")
        for line in MISSING_FOR_BOQ:
            out.append(f"- {line}\n")
        return "".join(out)

    # B. Dimensions extracted
    out.append("\n## B. Dimensions Extracted from Image\n\n")
    out.append("Every row below is what the drawing states. Nothing in this section is assumed.\n\n")
    out.append("| Dimension | Value | Source |\n|---|---|---|\n")
    units = str(reading.get("units_primary") or "unmarked").replace("_", " ")
    rows = [
        ("Overall length", reading.get("overall_length"), units, reading.get("overall_source"), 2),
        ("Overall width", reading.get("overall_width"), units, reading.get("overall_source"), 2),
        ("Built-up area stated", reading.get("builtup_area_stated"),
         reading.get("builtup_area_units") or "", "printed on the sheet", 2),
        ("Floor height", reading.get("floor_height"), units, "printed on the sheet", 2),
        ("External wall thickness", reading.get("wall_thickness_external"), "mm",
         "printed on the sheet", 0),
        ("Internal wall thickness", reading.get("wall_thickness_internal"), "mm",
         "printed on the sheet", 0),
        ("Slab thickness", reading.get("slab_thickness_stated"), "mm", "printed on the sheet", 0),
        # A storey count is a count. "2.00 nos" reads as a measurement of
        # something that was never measured to two decimal places.
        ("Storeys", reading.get("storeys"), "nos", "printed on the sheet", 0),
    ]
    for label, value, unit, source, places in rows:
        if value is None:
            out.append(f"| {label} | *not on the drawing* | -- |\n")
        else:
            out.append(
                f"| {label} | {_n(value, places)} {unit} "
                f"| {str(source or '').replace('_', ' ')} |\n"
            )
    for label, key in (("Concrete grade", "concrete_grade_stated"),
                       ("Steel grade", "steel_grade_stated"),
                       ("Column size", "column_size_text"),
                       ("Beam size", "beam_size_text")):
        out.append(f"| {label} | {reading.get(key) or '*not stated*'} | as written |\n")

    # C. Area calculation
    out.append("\n## C. Area Calculation\n\n")
    if areas.rooms:
        out.append("| Space | Dimensions | Area (m2) | Area (sq ft) | Source |\n|---|---|---|---|---|\n")
        for room in areas.rooms:
            out.append(
                f"| {room.name} | {room.method} | {_n(room.area_m2)} | {_n(room.area_sqft, 1)} "
                f"| {room.source.replace('_', ' ')} |\n"
            )
        out.append(
            f"| **Carpet area (sum)** | | **{_n(areas.carpet_m2)}** | "
            f"**{_n(areas.carpet_sqft, 1)}** | |\n"
        )
    else:
        out.append("No room schedule could be read off this drawing.\n")

    out.append(
        f"\n- **Built-up area (one floor):** {_n(areas.builtup_m2)} m2 / "
        f"{_n(areas.builtup_sqft, 1)} sq ft -- {areas.builtup_basis}\n"
        f"- **Storeys:** {areas.storeys}"
        f"{'' if areas.storeys_measured else ' (assumed -- the sheet does not say)'}\n"
        f"- **Total built-up area:** {_n(areas.total_builtup_m2)} m2 / "
        f"{_n(_sqft(areas.total_builtup_m2), 1)} sq ft\n"
    )
    if areas.reconciliation:
        out.append(f"\n**Reconciliation.** {areas.reconciliation}\n")

    # D. Assumptions
    out.append("\n## D. Construction Assumptions\n\n")
    out.append(
        "None of the following was measured from the drawing. Each is a standard or a "
        "convention applied where the sheet is silent, and each is named on every quantity "
        "that uses it.\n\n"
    )
    out.append("| Assumption | Value | Weight | Basis |\n|---|---|---|---|\n")
    for entry in rates.table():
        out.append(
            f"| {entry['key'].replace('_', ' ')} | {entry['value']:g} {entry['unit']} "
            f"| {entry['weight']} | {entry['basis']} |\n"
        )
    if areas.notes:
        out.append("\n**Notes on this sheet:**\n")
        for note in areas.notes:
            out.append(f"- {note}\n")

    # E + F. Quantities
    out.append("\n## E. Quantity Calculations\n\n")
    groups: Dict[str, List[Quantity]] = {}
    for row in takeoff.quantities:
        groups.setdefault(row.group, []).append(row)
    for group, rows_in in groups.items():
        out.append(f"### {group.title()}\n\n")
        for row in rows_in:
            out.append(
                f"- **{row.item}** = {row.method} = **{_n(row.quantity)} {row.unit}**  \n"
                f"  *Basis:* {row.basis}  \n"
                f"  *Wastage:* {row.wastage_pct:g}% -> **{_n(row.final_quantity)} {row.unit}** "
                f"({row.confidence} confidence)\n"
            )
        out.append("\n")

    out.append("## F. Material Quantity Summary\n\n")
    out.append(
        "| Item | Estimated Quantity | Unit | Wastage % | Final Quantity | Basis/Assumption |\n"
        "|---|---|---|---|---|---|\n"
    )
    for row in takeoff.quantities:
        basis = row.basis if len(row.basis) <= 90 else row.basis[:87] + "..."
        out.append(
            f"| {row.item} | {_n(row.quantity)} | {row.unit} | {row.wastage_pct:g} "
            f"| {_n(row.final_quantity)} | {basis} |\n"
        )

    totals = takeoff.totals()
    out.append("\n### Consolidated totals\n\n")
    out.append("| Material | Quantity |\n|---|---|\n")
    for label, key, unit in (
        ("Total concrete", "concrete_m3", "m3"),
        ("Total steel", "steel_kg", "kg"),
        ("Total steel", "steel_tonnes", "tonnes"),
        ("Total cement", "cement_bags", "bags"),
        ("Total sand", "sand_m3", "m3"),
        ("Total aggregate", "aggregate_m3", "m3"),
        ("Total bricks", "bricks_nos", "nos"),
        ("Total masonry", "masonry_m3", "m3"),
        ("Total plaster area", "plaster_area_sqft", "sq ft"),
        ("Total flooring area", "flooring_area_sqft", "sq ft"),
        ("Floor tiles to order", "floor_tiles_m2", "m2"),
        ("Total paint area", "paint_area_sqft", "sq ft"),
        ("Doors", "doors_nos", "nos"),
        ("Windows", "windows_nos", "nos"),
    ):
        value = totals.get(key)
        out.append(f"| {label} | {_n(value)} {unit} |\n")

    # G. Confidence
    bands = takeoff.by_confidence()
    out.append("\n## G. Confidence/Accuracy Assessment\n\n")
    out.append(
        "**High confidence** -- computed from dimensions printed on the drawing, using "
        "code-standard constants:\n"
    )
    out.append(("- " + "\n- ".join(bands["high"]) if bands["high"] else "- *nothing in this band*") + "\n\n")
    out.append(
        "**Medium confidence** -- the geometry is sound but an ordinary trade convention "
        "(slab thickness, plaster thickness, wall thickness) stood in for a specification:\n"
    )
    out.append(("- " + "\n- ".join(bands["medium"]) if bands["medium"] else "- *nothing in this band*") + "\n\n")
    out.append(
        "**Low confidence** -- rests on an indicative rate and needs a drawing that does not "
        "exist here. Treat these as order-of-magnitude only:\n"
    )
    out.append(("- " + "\n- ".join(bands["low"]) if bands["low"] else "- *nothing in this band*") + "\n")

    # H. Missing
    out.append(f"\n## H. Missing Information Required for a Detailed BOQ\n\n{NOT_A_BOQ}\n\n")
    for line in MISSING_FOR_BOQ:
        out.append(f"- {line}\n")

    return "".join(out)
