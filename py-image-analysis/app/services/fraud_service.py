"""Four-stage fraud check for a submitted visit selfie.

The stages run in order and each answers a different question:

  1. SAME_USER_SAME_AREA   -- has this user already submitted this picture here?
  2. SAME_USER_ELSEWHERE   -- is this picture one they already used somewhere else?
  3. CROSS_USER_SAME_AREA  -- is another user submitting the same picture nearby?
  4. GLOBAL_NEAR_DUPLICATE -- does anything in the corpus match it almost exactly?

No stage blocks storage. Every submission that reaches the check is indexed,
including one stage 1 calls a duplicate -- a recycled selfie is evidence and
has to be kept. The stages report; the caller decides what to do about it.

If no stage produces a finding the image is reported clean.
"""
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.geo import bbox_filter, distance_to_hit
from app.core.image_id import content_id
from app.services.embedding_service import EmbeddingService

logger = logging.getLogger(__name__)


class Verdict(str, Enum):
    CLEAN = "clean"
    ALERT = "alert"
    DUPLICATE = "duplicate"


class FindingCode(str, Enum):
    DUPLICATE_SAME_AREA = "duplicate_same_area"
    REUSED_SAME_AREA = "reused_same_area"
    SCENE_MISMATCH = "scene_mismatch"
    REUSED_ELSEWHERE = "reused_elsewhere"
    SHARED_ACROSS_USERS = "shared_across_users"
    GLOBAL_NEAR_DUPLICATE = "global_near_duplicate"


# Ordered worst-first. The response's verdict is driven by the top finding.
SEVERITY = {
    FindingCode.DUPLICATE_SAME_AREA: 100,
    FindingCode.SHARED_ACROSS_USERS: 90,
    FindingCode.REUSED_ELSEWHERE: 80,
    FindingCode.REUSED_SAME_AREA: 70,
    FindingCode.GLOBAL_NEAR_DUPLICATE: 60,
    FindingCode.SCENE_MISMATCH: 40,
}


@dataclass
class Neighbour:
    image_id: str
    score: float
    distance_m: Optional[float]
    post_user: Optional[str]
    dealer_id: Optional[str]
    entry_timestamp: Optional[str]
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Finding:
    code: FindingCode
    stage: str
    message: str
    score: float
    neighbours: List[Neighbour]


@dataclass
class FraudReport:
    verdict: Verdict
    findings: List[Finding]
    stages_run: List[str]
    stage_details: Dict[str, Any]


def _as_neighbour(hit, lat: float, lon: float) -> Neighbour:
    metadata = hit.metadata or {}
    return Neighbour(
        image_id=hit.image_id,
        score=hit.score,
        distance_m=distance_to_hit(lat, lon, metadata),
        post_user=metadata.get("post_user"),
        dealer_id=metadata.get("dealer_id"),
        entry_timestamp=metadata.get("entry_timestamp"),
        metadata=metadata,
    )


class FraudDetectionService:
    """Runs the staged checks against the vector index.

    One embedding is computed for the submitted image and reused across all
    four stages; only the metadata filter changes between them, so the extra
    stages cost a scan of the namespace but no extra Gemini call.
    """

    def __init__(self, embedding_service: Optional[EmbeddingService] = None, settings=None):
        self.embeddings = embedding_service or EmbeddingService()
        self.settings = settings or get_settings()

    async def check(
        self,
        image_bytes: bytes,
        mime_type: str,
        post_user: str,
        latitude: float,
        longitude: float,
        top_k: Optional[int] = None,
    ) -> FraudReport:
        settings = self.settings
        top_k = top_k or settings.fraud_top_k

        # Upright, like every vector it is searched against. `query_sha` below is
        # still taken off the bytes as filed: that is the photograph's identity.
        query_bytes, query_mime = await self.embeddings.upright_copy(image_bytes, mime_type)
        embedding = await self.embeddings.gemini.embed_image(
            image_bytes=query_bytes, mime_type=query_mime, task_type="RETRIEVAL_QUERY"
        )
        # The same bytes already in the corpus under some other id would score
        # 1.0 against themselves. That is a real duplicate, so it is kept -- but
        # it is recorded so stage 1 can name it precisely.
        query_sha = content_id(image_bytes, prefix="sha")[4:]

        findings: List[Finding] = []
        stages_run: List[str] = []
        details: Dict[str, Any] = {}

        # --- stage 1: this user, this spot ----------------------------------
        stage = "same_user_same_area"
        stages_run.append(stage)
        near = await self._query(
            embedding,
            {"post_user": {"$eq": post_user}, **bbox_filter(latitude, longitude, settings.fraud_same_area_radius_m)},
            top_k,
            latitude, longitude,
            max_distance=settings.fraud_same_area_radius_m,
        )
        details[stage] = {"radius_m": settings.fraud_same_area_radius_m, "candidates": len(near)}

        if near:
            best = near[0]
            if best.score >= settings.fraud_duplicate_threshold:
                findings.append(Finding(
                    code=FindingCode.DUPLICATE_SAME_AREA, stage=stage, score=best.score,
                    message=(
                        f"Already uploaded: this image matches {best.image_id} at {best.score:.3f} "
                        f"({best.distance_m:.0f} m away)."
                    ),
                    neighbours=near[:5],
                ))
            elif best.score >= settings.fraud_high_threshold:
                findings.append(Finding(
                    code=FindingCode.REUSED_SAME_AREA, stage=stage, score=best.score,
                    message=(
                        f"Very similar to {best.image_id} ({best.score:.3f}) submitted "
                        f"{best.distance_m:.0f} m away by the same user."
                    ),
                    neighbours=near[:5],
                ))
            elif best.score <= settings.fraud_mismatch_threshold:
                findings.append(Finding(
                    code=FindingCode.SCENE_MISMATCH, stage=stage, score=best.score,
                    message=(
                        f"Same location, unrecognisable picture: the closest of "
                        f"{len(near)} prior visits within "
                        f"{settings.fraud_same_area_radius_m:.0f} m only scores {best.score:.3f}."
                    ),
                    neighbours=near[:5],
                ))

        duplicate = any(f.code is FindingCode.DUPLICATE_SAME_AREA for f in findings)

        # --- stage 2: this user, anywhere else ------------------------------
        stage = "same_user_elsewhere"
        stages_run.append(stage)
        elsewhere = await self._query(
            embedding, {"post_user": {"$eq": post_user}}, top_k, latitude, longitude,
            min_distance=settings.fraud_same_area_radius_m,
        )
        details[stage] = {"excluded_within_m": settings.fraud_same_area_radius_m, "candidates": len(elsewhere)}
        if elsewhere and elsewhere[0].score >= settings.fraud_high_threshold:
            best = elsewhere[0]
            findings.append(Finding(
                code=FindingCode.REUSED_ELSEWHERE, stage=stage, score=best.score,
                message=(
                    f"This user already submitted a near-identical picture ({best.score:.3f}) "
                    f"{_km(best.distance_m)} away, at dealer {best.dealer_id or 'unknown'}."
                ),
                neighbours=elsewhere[:5],
            ))

        # --- stage 3: other users, wider radius -----------------------------
        stage = "cross_user_same_area"
        stages_run.append(stage)
        cross = await self._query(
            embedding,
            {"post_user": {"$ne": post_user}, **bbox_filter(latitude, longitude, settings.fraud_cross_user_radius_m)},
            top_k, latitude, longitude,
            max_distance=settings.fraud_cross_user_radius_m,
        )
        details[stage] = {"radius_m": settings.fraud_cross_user_radius_m, "candidates": len(cross)}
        if cross and cross[0].score >= settings.fraud_cross_user_threshold:
            best = cross[0]
            findings.append(Finding(
                code=FindingCode.SHARED_ACROSS_USERS, stage=stage, score=best.score,
                message=(
                    f"User {best.post_user} submitted a near-identical picture ({best.score:.3f}) "
                    f"{best.distance_m:.0f} m away."
                ),
                neighbours=cross[:5],
            ))

        # --- stage 4: whole corpus ------------------------------------------
        stage = "global_near_duplicate"
        stages_run.append(stage)
        already_seen = {n.image_id for f in findings for n in f.neighbours}
        corpus = await self._query(embedding, None, top_k, latitude, longitude)
        fresh = [n for n in corpus if n.image_id not in already_seen]
        details[stage] = {"candidates": len(corpus)}
        if fresh and fresh[0].score >= settings.fraud_duplicate_threshold:
            best = fresh[0]
            findings.append(Finding(
                code=FindingCode.GLOBAL_NEAR_DUPLICATE, stage=stage, score=best.score,
                message=(
                    f"An almost identical image is already in the database: {best.image_id} "
                    f"({best.score:.3f}, user {best.post_user or 'unknown'})."
                ),
                neighbours=fresh[:5],
            ))

        findings.sort(key=lambda f: (-SEVERITY[f.code], -f.score))

        if duplicate:
            verdict = Verdict.DUPLICATE
        elif findings:
            verdict = Verdict.ALERT
        else:
            verdict = Verdict.CLEAN

        details["query_sha256"] = query_sha
        return FraudReport(
            verdict=verdict,
            findings=findings,
            stages_run=stages_run,
            stage_details=details,
        )

    async def _query(
        self,
        embedding,
        filter_metadata: Optional[Dict[str, Any]],
        top_k: int,
        lat: float,
        lon: float,
        max_distance: Optional[float] = None,
        min_distance: Optional[float] = None,
    ) -> List[Neighbour]:
        """Search, then trim the bounding box down to a true radius.

        `min_distance` is how stage 2 excludes the spot stage 1 already
        covered; a metadata filter cannot express "outside this box", so the
        exclusion happens here, after the exact distance is known.
        """
        hits = await self.embeddings._search(embedding, top_k, filter_metadata)
        neighbours = [_as_neighbour(hit, lat, lon) for hit in hits]

        if max_distance is not None:
            neighbours = [n for n in neighbours if n.distance_m is not None and n.distance_m <= max_distance]
        if min_distance is not None:
            neighbours = [n for n in neighbours if n.distance_m is None or n.distance_m > min_distance]

        neighbours.sort(key=lambda n: -n.score)
        return neighbours


def _km(distance_m: Optional[float]) -> str:
    if distance_m is None:
        return "an unknown distance"
    if distance_m >= 1000:
        return f"{distance_m / 1000:.1f} km"
    return f"{distance_m:.0f} m"


def get_fraud_service() -> FraudDetectionService:
    return FraudDetectionService()
