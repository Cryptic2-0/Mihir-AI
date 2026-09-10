"""Geographic helpers for the location-aware fraud checks."""
import math
from typing import Any, Dict, Optional, Tuple

EARTH_RADIUS_M = 6371008.8
# Metres per degree of latitude. Longitude shrinks with the cosine of the
# latitude, so it is computed per call rather than fixed.
METRES_PER_DEG_LAT = 111_320.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two WGS84 points."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, max(0.0, a))))


def bounding_box(lat: float, lon: float, radius_m: float) -> Tuple[float, float, float, float]:
    """Return (min_lat, max_lat, min_lon, max_lon) enclosing the radius.

    A box, not a circle: it is what a metadata range filter can express. It
    over-selects by up to ~27% in area at the corners, which the exact
    haversine check downstream then trims.
    """
    dlat = radius_m / METRES_PER_DEG_LAT
    # cos() collapses to 0 at the poles; clamp so the box stays finite.
    cos_lat = max(math.cos(math.radians(lat)), 1e-6)
    dlon = radius_m / (METRES_PER_DEG_LAT * cos_lat)
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


def bbox_filter(lat: float, lon: float, radius_m: float) -> Dict[str, Any]:
    """A Pinecone metadata filter selecting everything inside the bounding box.

    Range operators only apply to numeric metadata, which is why ingestion
    stores latitude and longitude as floats rather than strings.
    """
    min_lat, max_lat, min_lon, max_lon = bounding_box(lat, lon, radius_m)
    return {
        "latitude": {"$gte": min_lat, "$lte": max_lat},
        "longitude": {"$gte": min_lon, "$lte": max_lon},
    }


def distance_to_hit(lat: float, lon: float, metadata: Optional[Dict[str, Any]]) -> Optional[float]:
    """Exact distance from the query point to a hit, or None if it has no fix."""
    if not metadata:
        return None
    hit_lat, hit_lon = metadata.get("latitude"), metadata.get("longitude")
    if hit_lat is None or hit_lon is None:
        return None
    try:
        return haversine_m(lat, lon, float(hit_lat), float(hit_lon))
    except (TypeError, ValueError):
        return None
