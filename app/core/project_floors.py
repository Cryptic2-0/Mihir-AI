"""How many floors the building is meant to have, from the CRM's own estimate.

`app/core/floor_stage.py` resolves which floor a site's work is on. This supplies
the other half of the headline -- the *of N* -- from `recomend_project_tbl`, the
estimate a field officer captured when the IHB was created.

**The estimate is a foreign key, not a count.** `total_floor` holds an id from
`stages_construction_tbl`, and that table's `floor` column is the number of
floors: id 4 is `1 Floor[G]`, id 7 is `4 Floors[G+3]`, id 10 is `6 Floors[G+5]`.
Measured on the live database, `total_floor`'s value set is exactly
`{0, 4, 5, 6, 7, 9, 10}` -- precisely the id set of that table's floor rows, and
the same domain `stages_constuction_val_tbl.floor_id` uses. Reading it as a raw
count would report a six-floor plan as a ten-floor one.

**`noofFloor` is not the floor count and is never used as one here.** It is a raw
integer 0-11 that disagrees constantly: 93,120 rows carry `total_floor = 4` (one
floor) beside `noofFloor = 4`, and its mean drifted from 1.87 in 2019 to 4.15 in
2026, which is a changed form default rather than taller houses. It is carried on
every answer, unused, so the choice can be audited and reversed from stored rows
instead of a second pass over the CRM. `FLOOR_ESTIMATE_COLUMN` switches which one
is authoritative.

**An account is not a site, which is why this picks rather than looks up.**
Measured: dealer 2119875 -- a Dealer, account type 1 -- is attached to 129
projects, while the IHB OWNER account on the same project is attached to one. This
service reads only account type 10 (`ACCOUNT_TYPE_ID`), so the one-project case is
the common one; but where an account has several, the project is chosen by
**distance from the site's own fix**, using the same `SITE_CLUSTER_RADIUS_M` that
decides whether two visits are one site anywhere else in this service. With no fix
on either side, the most recent project wins and `basis` says so.

`proCurrentStatus` is carried and never used to produce a reading. It is the CRM's
own declared stage on the same id domain -- project 422943 reads `total_floor = 7`
(four floors estimated) beside `proCurrentStatus = 7` (`3rd Floor (G+3)`) -- so it
is what somebody typed, not what a photograph shows. Keeping both is the point: a
disagreement between the declaration and the observation is a finding about one of
them.

**Nothing here spends anything** beyond one indexed `IN (...)` against the CRM's
MySQL, batched per call and cached per dealer for the process's life.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "ProjectFloors",
    "choose",
    "decode_floors",
    "estimate_column",
    "read_floors",
]

# Which column is authoritative. `total_floor` decoded through
# `stages_construction_tbl` is the measured answer; `noof_floor` is here so the
# decision is a setting rather than a rewrite. See the module docstring.
_COLUMNS = ("total_floor", "noof_floor")


def estimate_column(given: Optional[str] = None) -> str:
    """Which CRM column the floor count is read from. `total_floor` by default."""
    if given:
        name = str(given).strip().lower()
        if name in _COLUMNS:
            return name
    try:
        from app.config import get_settings

        name = str(getattr(get_settings(), "floor_estimate_column", "") or "").strip().lower()
        if name in _COLUMNS:
            return name
    except Exception:
        pass
    return "total_floor"


def _radius_m(given: Optional[float] = None) -> float:
    """How far a project fix may be from a site fix and still be that site.

    `SITE_CLUSTER_RADIUS_M`, the same number `site_progress` joins a site's visits
    on, so "one site" means one thing in this service rather than two.
    """
    if given is not None:
        try:
            return float(given)
        except (TypeError, ValueError):
            pass
    try:
        from app.config import get_settings

        return float(get_settings().site_cluster_radius_m)
    except Exception:
        return 150.0


@dataclass
class ProjectFloors:
    """One account's floor estimate, and everything needed to argue with it."""

    dealer_id: str = ""
    project_id: Optional[int] = None
    project_date: Optional[str] = None
    account_type_id: Optional[int] = None
    # The decoded count -- what `floor_stage.resolve` takes as `floors_estimated`.
    floors_estimated: Optional[int] = None
    floors_label: Optional[str] = None
    # As stored, undecoded, so the decode can be checked from the saved row.
    total_floor_raw: Optional[int] = None
    noof_floor: Optional[int] = None
    # The CRM's own declared stage. Recorded, never used to produce a reading.
    pro_current_status: Optional[int] = None
    # How many projects the account had, and how this one was chosen out of them.
    project_count: int = 0
    basis: str = "none"
    distance_m: Optional[float] = None
    message: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "dealer_id": self.dealer_id,
            "project_id": self.project_id,
            "project_date": self.project_date,
            "account_type_id": self.account_type_id,
            "floors_estimated": self.floors_estimated,
            "floors_label": self.floors_label,
            "total_floor_raw": self.total_floor_raw,
            "noof_floor": self.noof_floor,
            "pro_current_status": self.pro_current_status,
            "project_count": self.project_count,
            "basis": self.basis,
            "distance_m": self.distance_m,
            "message": self.message,
        }


def decode_floors(row: Dict[str, Any], column: Optional[str] = None) -> Optional[int]:
    """The floor count off one candidate row, by the configured column.

    `total_floor` is decoded by the join `visit_db` already did -- `floors_estimated`
    on the row is `stages_construction_tbl.floor`. A `total_floor` the join could
    not resolve (an id not in that table, or 0 for "not answered") comes back None
    rather than being passed through as a count, which is the whole bug this
    function exists to prevent.
    """
    which = estimate_column(column)
    if which == "noof_floor":
        value = row.get("noof_floor")
    else:
        value = row.get("floors_estimated")
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _metres(one: Tuple[float, float], two: Tuple[float, float]) -> float:
    """Great-circle metres between two fixes. The same haversine as elsewhere."""
    lat1, lon1 = math.radians(one[0]), math.radians(one[1])
    lat2, lon2 = math.radians(two[0]), math.radians(two[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6_371_000.0 * math.asin(min(1.0, math.sqrt(a)))


def choose(
    candidates: List[Dict[str, Any]],
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    *,
    radius_m: Optional[float] = None,
    column: Optional[str] = None,
) -> ProjectFloors:
    """One project out of an account's several, and why that one.

    Three bases, in the order they are tried, and each is recorded on the answer:

      `fix`     the nearest project to the site's own fix, inside the site radius.
                The only basis that is actually about this site.
      `only`    the account had exactly one project. Nothing to choose.
      `recent`  the most recent by date, because nothing could be matched on the
                ground. Weakest, and `project_count` says how many it was picked
                out of -- a floor estimate chosen out of 129 is barely evidence,
                and a reader has to be able to see that.
    """
    rows = [row for row in candidates if isinstance(row, dict)]
    if not rows:
        return ProjectFloors(
            basis="none",
            message="This account has no project row in the CRM, so no floor estimate was "
                    "recorded for it. The floor and the rung still read; only the 'of N' is "
                    "missing.",
        )

    picked: Optional[Dict[str, Any]] = None
    basis, distance = "recent", None

    if latitude is not None and longitude is not None:
        radius = _radius_m(radius_m)
        near: List[Tuple[float, Dict[str, Any]]] = []
        for row in rows:
            lat, lon = row.get("latitude"), row.get("longitude")
            if lat is None or lon is None:
                continue
            gap = _metres((float(latitude), float(longitude)), (float(lat), float(lon)))
            if radius <= 0 or gap <= radius:
                near.append((gap, row))
        if near:
            distance, picked = min(near, key=lambda pair: pair[0])
            basis = "fix"

    if picked is None:
        picked = rows[0]  # `visit_db` ordered them newest first
        basis = "only" if len(rows) == 1 else "recent"

    floors = decode_floors(picked, column)
    answer = ProjectFloors(
        dealer_id=str(picked.get("dealer_id") or ""),
        project_id=picked.get("project_id"),
        project_date=picked.get("project_date"),
        account_type_id=picked.get("account_type_id"),
        floors_estimated=floors,
        floors_label=picked.get("floors_label"),
        total_floor_raw=picked.get("total_floor_raw"),
        noof_floor=picked.get("noof_floor"),
        pro_current_status=picked.get("pro_current_status"),
        project_count=len(rows),
        basis=basis,
        distance_m=None if distance is None else round(distance, 1),
    )

    if floors is None:
        answer.message = (
            f"Project {answer.project_id} has no usable floor estimate: "
            f"total_floor is {answer.total_floor_raw!r}, which the CRM's own stage table does "
            f"not resolve to a floor count. Reported as absent rather than guessed."
        )
    elif basis == "recent" and len(rows) > 1:
        answer.message = (
            f"Chosen as the most recent of {len(rows)} projects on this account, because "
            f"neither the visit nor the projects carried a fix close enough to match on the "
            f"ground. An estimate picked this way is weak evidence about THIS site."
        )
    elif basis == "fix":
        answer.message = (
            f"Matched to the project {answer.distance_m:.0f} m from the site fix, out of "
            f"{len(rows)} on this account."
        )
    return answer


def read_floors(
    dealer_ids: Iterable[str],
    *,
    visit_db=None,
    fixes: Optional[Dict[str, Tuple[float, float]]] = None,
    column: Optional[str] = None,
    radius_m: Optional[float] = None,
) -> Dict[str, ProjectFloors]:
    """The floor estimate for several accounts at once. One query, then arithmetic.

    `fixes` is `dealer_id -> (latitude, longitude)` for the site each account is
    being read at, and it is what turns a lookup into a choice. Omit it and every
    answer comes back on the `recent`/`only` basis, which is correct and weaker.

    A CRM that cannot be reached is not an error here: every account comes back
    with `basis="none"` and a message, because a missing floor estimate costs a
    reading its "of N" and must never cost it the reading.
    """
    wanted = [str(one).strip() for one in dealer_ids if str(one or "").strip()]
    if not wanted:
        return {}

    try:
        if visit_db is None:
            from app.core.visit_db import get_visit_db

            visit_db = get_visit_db()
        candidates = visit_db.floor_estimate_candidates(wanted)
    except Exception as exc:
        logger.warning("Floor estimates could not be read: %s", exc)
        return {
            number: ProjectFloors(
                dealer_id=number,
                basis="none",
                message=f"The CRM could not be read for a floor estimate: {exc}",
            )
            for number in dict.fromkeys(wanted)
        }

    found: Dict[str, ProjectFloors] = {}
    for number in dict.fromkeys(wanted):
        fix = (fixes or {}).get(number) or (None, None)
        answer = choose(
            candidates.get(number) or [],
            fix[0],
            fix[1],
            radius_m=radius_m,
            column=column,
        )
        answer.dealer_id = number
        found[number] = answer
    return found
