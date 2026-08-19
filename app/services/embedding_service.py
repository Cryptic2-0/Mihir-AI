"""Business logic for image ingestion, matching and search."""
import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core import costing, scene_match
from app.core.costing import Usage
from app.core.gemini_client import GeminiAPIError, get_gemini_client
from app.core.image_store import content_id, get_image_store, validate_image_id
from app.core.match_record import get_match_record_store
from app.core.scene_record import get_scene_record_store
from app.core.uploads import sanitize_metadata
from app.core.url_record import get_url_record_store
from app.core.vector_store import get_scene_vector_store, get_vector_store
from app.core.vision_client import SceneAnalysis, get_vision_client
from app.models.schemas import EmbedResult, SceneReport, SearchResultItem, UsageReport

logger = logging.getLogger(__name__)

# A validated image id can never contain ":", so a scene vector id can never
# collide with one, in this namespace or any other.
SCENE_ID_SUFFIX = "::scene"


def scene_vector_id(image_id: str) -> str:
    return f"{image_id}{SCENE_ID_SUFFIX}"


def sql_timestamp() -> str:
    """Now, as a `TIMESTAMP` literal.

    One spelling everywhere -- vector metadata, the URL log, the match log, the
    scene log -- so a row written to the database and the same value read back
    off a vector are the same string. ISO 8601's `T` and `+00:00` are rejected
    by `TIMESTAMP`.
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def usage_report(usage: Usage, settings=None) -> UsageReport:
    return UsageReport(**usage.to_dict(settings))


def _usage_from_report(report: Optional[UsageReport]) -> Usage:
    """The inverse, so an ingest's usage can be added to a caller's running total."""
    if report is None:
        return Usage(estimated=False)
    return Usage(
        vision_input_tokens=report.vision_input_tokens,
        vision_output_tokens=report.vision_output_tokens,
        vision_thought_tokens=report.vision_thought_tokens,
        image_embed_tokens=report.image_embed_tokens,
        scene_embed_tokens=report.scene_embed_tokens,
        estimated=report.estimated,
    )


def scene_report_from_analysis(scene: SceneAnalysis) -> SceneReport:
    """The probe's answers in the shape the API reports them."""
    return SceneReport(
        status="success",
        people_count=scene.people_count,
        scene=scene.scene,
        construction_state=scene.construction_state,
        summary=scene.summary,
        equipment=list(scene.equipment),
        materials=list(scene.materials),
        activity_level=scene.activity_level,
        ppe_observed=scene.ppe_observed,
        model=scene.model or None,
        scene_text=scene.to_text(),
        fields=dict(scene.fields),
    )


def scene_report_from_record(record: Optional[Dict[str, Any]]) -> Optional[SceneReport]:
    """Turn a CSV row back into the report shape the API already returns.

    Same model as the one ingestion hands back, so a caller reading a search
    hit's scene does not have to special-case where it came from.
    """
    if not record:
        return None
    from app.core.image_fields import MODEL_FIELDS

    return SceneReport(
        status="success",
        # Only the names the record actually carries: a row written before a
        # field existed should read as silent on it, not as null-answered.
        fields={name: record[name] for name in MODEL_FIELDS if name in record},
        people_count=record.get("people_count"),
        scene=record.get("scene"),
        construction_state=record.get("construction_state"),
        summary=record.get("summary"),
        equipment=list(record.get("equipment") or []),
        materials=list(record.get("materials") or []),
        activity_level=record.get("activity_level"),
        ppe_observed=list(record.get("ppe_observed") or []),
        model=record.get("vision_model"),
        indexed=bool(record.get("scene_indexed")),
        scene_vector_id=record.get("scene_vector_id"),
        scene_text=record.get("scene_text"),
        recorded=True,
    )


@dataclass
class StoredImage:
    """Outcome of persisting a query image during a match request.

    Carries the ingest's scene answers when there were any, so a /match that
    indexed its upload is not billed for a second probe of the same picture.
    """

    image_id: str
    stored: bool
    indexed: bool
    scene: Optional[SceneReport] = None
    usage: Usage = field(default_factory=lambda: Usage(estimated=False))


class EmbeddingService:
    """Coordinates the embedding provider, the vector index and the file store.

    Both Pinecone's client and the local file store are synchronous, so every
    call into them is dispatched to a worker thread; running them inline would
    block the event loop and stall all other in-flight requests.
    """

    def __init__(self, gemini_client=None, vector_store=None, image_store=None, vision_client=None, scene_store=None, record_store=None, url_store=None, match_store=None):
        self.settings = get_settings()
        self.gemini = gemini_client or get_gemini_client()
        self.store = vector_store or get_vector_store()
        self.images = image_store or get_image_store()
        # Resolved on first use: an instance that only serves searches has no
        # reason to open the vision endpoint or the scene namespace.
        self._vision = vision_client
        self._scenes = scene_store
        self._records = record_store
        self._urls = url_store
        self._matches = match_store

    @property
    def vision(self):
        """The vision probe, or None when scene analysis is switched off."""
        if not self.settings.scene_analysis_enabled:
            return None
        if self._vision is None:
            self._vision = get_vision_client()
        return self._vision

    @property
    def scenes(self):
        """The scene-description vector store (its own namespace)."""
        if self._scenes is None:
            self._scenes = get_scene_vector_store()
        return self._scenes

    @property
    def records(self):
        """The `image_scenes` table -- the readable copy of the scene answers."""
        if self._records is None:
            self._records = get_scene_record_store()
        return self._records

    @property
    def urls(self):
        """The `image_urls` table -- submitted links, keyed by the URL itself."""
        if self._urls is None:
            self._urls = get_url_record_store()
        return self._urls

    @property
    def matches(self):
        """The `image_matches` table -- one row per candidate considered."""
        if self._matches is None:
            self._matches = get_match_record_store()
        return self._matches

    # --- ingestion ----------------------------------------------------------

    async def ingest_image(self, image_bytes: bytes, mime_type: str, image_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None, store_file: bool = True, with_scene: Optional[bool] = None) -> EmbedResult:
        """Embed an image, read its scene, index both vectors, and index it.

        Returns a per-item result rather than raising, so batch callers get a
        partial success instead of an all-or-nothing failure. Only the image
        embedding is load-bearing: a failed scene probe is reported on the
        result and the image is still indexed.

        `store_file` keeps a local copy of the bytes. The main API leaves it
        off: the image was fetched from a URL that is recorded on the vector and
        in the URL log, so a second copy on our disk earns nothing and grows
        without bound. A caller that uploaded bytes has no such URL and stores.

        `with_scene` overrides SCENE_ANALYSIS_ENABLED for this one image. None
        follows the setting; False is the vector-only path, which is the
        difference between $0.002828 and $0.000181 an image and so is worth
        being a per-request decision rather than a deployment-wide one. It can
        only ever switch the probe *off*: a run cannot turn on a vision client
        the install was started without.
        """
        resolved_id = image_id or content_id(image_bytes)
        # Kept outside the try so the failure path can report it. Google bills
        # for a call that answered, whatever happened to the ingest afterwards,
        # and an error result that says nothing about what it spent is how a
        # run of nothing but failures reports itself as free.
        usage = Usage(estimated=False)
        try:
            validate_image_id(resolved_id)
            embedding, scene, scene_error, burned, embed_error = await self._embed_and_probe(
                image_bytes, mime_type, with_scene=with_scene
            )
            # Counted before the embed's failure is raised: the probe ran
            # alongside it and is billed whether or not the embed survived.
            usage = costing.from_scene(scene) + costing.from_usage_metadata(burned)
            if embed_error is not None:
                raise embed_error
            usage = usage + Usage(image_embed_tokens=costing.IMAGE_EMBED_TOKENS)

            filename = (
                await run_in_threadpool(self.images.save, resolved_id, image_bytes, mime_type)
                if store_file
                else None
            )

            meta = sanitize_metadata(dict(metadata or {}))
            meta["mime_type"] = mime_type
            if filename is not None:
                # Absent rather than blank when nothing was written, so "is
                # there a local copy" is answerable from the metadata alone.
                meta["filename"] = filename
            meta["content_sha256"] = content_id(image_bytes, prefix="sha")[4:]
            meta["size_bytes"] = len(image_bytes)
            meta["dimensions"] = len(embedding)
            meta["ingested_at"] = sql_timestamp()
            if scene is not None:
                # On the image vector too, so /images/{id} and every search hit
                # carry the scene without a second lookup.
                meta.update(sanitize_metadata(scene.to_metadata()))

            # The scene vector goes in *before* the image vector, so the image
            # vector's metadata can state whether it exists and under what id.
            # A match hit is then answerable from Pinecone alone -- no CSV, no
            # second query -- which is what makes the two sides interchangeable.
            report, scene_usage = await self._index_scene(
                resolved_id, scene, scene_error, meta, with_scene=with_scene
            )
            usage = usage + scene_usage
            meta.update(self._ingest_metadata(report, usage))

            await run_in_threadpool(
                self.store.upsert, ids=[resolved_id], embeddings=[embedding], metadatas=[meta]
            )
            await self._record_scene(resolved_id, scene, report, usage, meta)
            return EmbedResult(
                image_id=resolved_id,
                status="success",
                dimensions=len(embedding),
                scene=report,
                # Read off the metadata rather than off `store_file`, so a caller
                # that saved the copy itself and passed the name in is reported
                # as having a copy -- which it has.
                stored=bool(meta.get("filename")),
                filename=meta.get("filename"),
                usage=usage_report(usage, self.settings),
            )
        except Exception as exc:
            logger.exception("Failed to ingest image_id=%s", resolved_id)
            return EmbedResult(
                image_id=resolved_id,
                status="error",
                message=str(exc),
                # Whatever had been billed by the time this fell over. Zero when
                # it failed before any call went out, which is the honest answer
                # in that case rather than a missing one.
                usage=usage_report(usage, self.settings),
            )

    def _ingest_metadata(self, report: SceneReport, usage: Usage) -> Dict[str, Any]:
        """The rest of the ingest record, for the image vector's metadata.

        Everything `scenes.csv` holds that the scene answers alone do not: what
        happened to the scene vector, and what the whole ingest cost. Written so
        Pinecone is a complete record of the ingest rather than a pointer to one
        -- a match hit carries the tokens and dollars its image was indexed for,
        with no local file involved.
        """
        return sanitize_metadata(
            {
                "scene_status": report.status,
                "scene_indexed": report.indexed,
                "scene_vector_id": report.scene_vector_id,
                "scene_text": report.scene_text,
                "vision_input_tokens": usage.vision_input_tokens,
                "vision_output_tokens": usage.vision_output_tokens,
                "vision_thought_tokens": usage.vision_thought_tokens,
                "image_embed_tokens": usage.image_embed_tokens,
                "scene_embed_tokens": usage.scene_embed_tokens,
                "total_tokens": usage.total_tokens,
                "cost_usd": round(usage.cost_usd(self.settings), 8),
            }
        )

    # --- scene analysis -----------------------------------------------------

    async def _embed_and_probe(self, image_bytes: bytes, mime_type: str, with_scene: Optional[bool] = None) -> Tuple[Optional[List[float]], Optional[SceneAnalysis], Optional[str], Dict[str, Any], Optional[Exception]]:
        """Embed the image and read its scene concurrently.

        Two different endpoints and neither result feeds the other, so running
        them in sequence would only add the slower one's latency to every
        ingest.

        The fourth return value is what a *failed* probe was billed for, which
        is zero on success and on a failure that never reached the model.

        The fifth is the embed's own failure, **returned rather than raised**.
        The two calls run together, so an embed that fails does so alongside a
        probe that may well have succeeded and been billed for it -- and
        letting the embed's exception out of the gather would discard that
        answer along with its cost. The caller raises it a moment later, once
        the probe's spend has been counted.
        """
        # None follows the setting; False switches the probe off for this image.
        # Never the other way round -- `self.vision` is already None when the
        # install has no vision client, and a request cannot conjure one.
        vision = None if with_scene is False else self.vision
        embed = self.gemini.embed_image(
            image_bytes=image_bytes, mime_type=mime_type, task_type="RETRIEVAL_DOCUMENT"
        )
        if vision is None:
            try:
                return await embed, None, None, {}, None
            except Exception as exc:
                # No probe ran, so nothing was spent that needs preserving --
                # but the shape of the answer stays the same either way.
                return None, None, None, {}, exc

        embedding, probe = await asyncio.gather(
            embed, self._probe(vision, image_bytes, mime_type), return_exceptions=True
        )
        if isinstance(probe, BaseException):
            # _probe does not raise, so this is belt-and-braces.
            scene, error, burned = None, str(probe), {}
        else:
            scene, error, burned = probe

        if isinstance(embedding, BaseException):
            if not isinstance(embedding, Exception):
                # Cancellation is the run being torn down, not an ingest that
                # failed; it has to keep propagating.
                raise embedding
            return None, scene, error, burned, embedding
        return embedding, scene, error, burned, None

    @staticmethod
    async def _probe(vision, image_bytes: bytes, mime_type: str) -> Tuple[Optional[SceneAnalysis], Optional[str], Dict[str, Any]]:
        """Run the vision probe. Never raises.

        The probe is an extra, and the free tier rate-limits it hard enough
        that failures are expected; losing the image's embedding over one would
        be the wrong trade.
        """
        try:
            scene = await vision.analyse_image(image_bytes=image_bytes, mime_type=mime_type)
            return scene, None, {}
        except GeminiAPIError as exc:
            logger.warning("Scene analysis failed: %s", exc)
            return None, str(exc), exc.usage
        except Exception as exc:
            logger.warning("Scene analysis failed: %s", exc)
            return None, str(exc), {}

    async def _index_scene(self, image_id: str, scene: Optional[SceneAnalysis], error: Optional[str], image_meta: Dict[str, Any], with_scene: Optional[bool] = None) -> Tuple[SceneReport, Usage]:
        """Embed the scene description and store it in the scene namespace.

        Returns the report and the tokens the second embed spent, which is
        zero when SCENE_INDEX_TEXT is off or the call failed.

        A probe that was never asked to run reports "disabled", not "error" --
        whether it was switched off by the setting or by this one request. The
        difference matters downstream: an error means a scene is missing that
        should be there, and something should go and get it.
        """
        if with_scene is False or not self.settings.scene_analysis_enabled:
            return SceneReport(status="disabled"), Usage(estimated=False)
        if scene is None:
            return (
                SceneReport(status="error", message=error or "The vision probe returned nothing"),
                Usage(estimated=False),
            )

        report = scene_report_from_analysis(scene)
        text = report.scene_text or ""
        if not self.settings.scene_index_text:
            return report, Usage(estimated=False)

        scene_id = scene_vector_id(image_id)
        try:
            vector = await self.gemini.embed_text(text=text, task_type="RETRIEVAL_DOCUMENT")
            # Carry the image's metadata across, so a scene search can still be
            # filtered by user, dealer or location.
            meta = dict(image_meta)
            meta.update({"parent_image_id": image_id, "vector_type": "scene", "scene_text": text})
            await run_in_threadpool(
                self.scenes.upsert, ids=[scene_id], embeddings=[vector], metadatas=[meta]
            )
        except Exception as exc:
            logger.warning("Could not index the scene description for image_id=%s: %s", image_id, exc)
            report.message = f"The scene description was not indexed: {exc}"
            return report, Usage(estimated=False)

        report.indexed = True
        report.scene_vector_id = scene_id
        return report, Usage(scene_embed_tokens=costing.estimate_text_tokens(text))

    async def _record_scene(self, image_id: str, scene: Optional[SceneAnalysis], report: SceneReport, usage: Usage, image_meta: Dict[str, Any]) -> None:
        """Write the readable row that the vector is joined to.

        Best effort, and deliberately last: the vectors are the working index,
        and a disk that will not take a CSV row is not a reason to fail an
        ingest that has already succeeded everywhere else.
        """
        if not self.settings.scene_log_enabled or scene is None:
            return
        row = {
            # The questionnaire first, so the eight names below -- which are
            # aliases into it -- win on the keys the two share.
            **scene.to_row(),
            "image_id": image_id,
            "created_at": sql_timestamp(),
            "people_count": scene.people_count,
            "scene": scene.scene,
            "construction_state": scene.construction_state,
            "summary": scene.summary,
            "equipment": list(scene.equipment),
            "materials": list(scene.materials),
            "activity_level": scene.activity_level,
            "ppe_observed": scene.ppe_observed,
            "scene_text": scene.to_text(),
            "scene_vector_id": report.scene_vector_id,
            "scene_indexed": report.indexed,
            "vision_model": scene.model,
            "answer_temperature": scene.answer_temperature,
            "scene_truncated": scene.truncated,
            "vision_input_tokens": usage.vision_input_tokens,
            "vision_output_tokens": usage.vision_output_tokens,
            "vision_thought_tokens": usage.vision_thought_tokens,
            "image_embed_tokens": usage.image_embed_tokens,
            "scene_embed_tokens": usage.scene_embed_tokens,
            "total_tokens": usage.total_tokens,
            "cost_usd": round(usage.cost_usd(self.settings), 8),
            "filename": image_meta.get("filename"),
            "mime_type": image_meta.get("mime_type"),
            "content_sha256": image_meta.get("content_sha256"),
        }
        try:
            await run_in_threadpool(self.records.put, row)
            report.recorded = True
        except Exception as exc:
            logger.warning("Could not write the scene record for image_id=%s: %s", image_id, exc)

    # --- the URL log --------------------------------------------------------

    async def record_url(self, source_url: str, result: Optional[EmbedResult] = None, message: Optional[str] = None, size_bytes: int = 0, mime_type: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Log one submitted URL and what became of it.

        Called for failures as well as successes -- a link that would not
        download is the single most useful thing this file records, and it is
        the one outcome that never reaches `ingest_image` at all.

        Best effort, and deliberately last: the vectors are the working index,
        and a database that will not take a row is not a reason to fail an
        ingest that has already succeeded everywhere else.
        """
        if not self.settings.url_log_enabled or not source_url:
            return
        scene = result.scene if result is not None else None
        usage = result.usage if result is not None else None
        row = {
            "source_url": source_url,
            "image_id": result.image_id if result is not None and result.status == "success" else "",
            "ingested_at": sql_timestamp(),
            "status": result.status if result is not None else "error",
            "message": message or (result.message if result is not None else None),
            "mime_type": mime_type,
            "content_sha256": (metadata or {}).get("content_sha256"),
            "size_bytes": size_bytes,
            "vector_indexed": result is not None and result.status == "success",
            "scene_indexed": bool(scene is not None and scene.indexed),
            "dimensions": result.dimensions if result is not None else 0,
            "total_tokens": usage.total_tokens if usage is not None else 0,
            "cost_usd": usage.cost_usd if usage is not None else 0.0,
            "metadata_json": json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
        }
        try:
            await run_in_threadpool(self.urls.put, row)
        except Exception as exc:
            logger.warning("Could not write the URL record for %s: %s", source_url, exc)

    async def url_records(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        status: Optional[str] = None,
        image_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """One page of the URL log, filtered in SQL.

        The filter and the window both go to the database. They used to be
        applied in Python to a full read of the CSV, which was free when the
        whole log was already in memory and is not free now -- "read a million
        rows to show fifty" is the mistake the table exists to avoid.
        """
        if not self.settings.url_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.urls.all, limit, offset, status, image_id)
        except Exception as exc:
            logger.warning("Could not read the URL records: %s", exc)
            return []

    async def url_record(self, source_url: str) -> Optional[Dict[str, Any]]:
        if not self.settings.url_log_enabled:
            return None
        return await run_in_threadpool(self.urls.get, source_url)

    async def known_urls(self, urls: List[str]) -> Set[str]:
        """Which of these links the log has already seen, in one query.

        An empty set when the log is off or unreadable, which is the safe
        direction: a caller using this to skip work will do the work rather than
        skip something it could not confirm.
        """
        if not self.settings.url_log_enabled or not urls:
            return set()
        try:
            return await run_in_threadpool(self.urls.known, urls)
        except Exception as exc:
            logger.warning("Could not check which URLs are already logged: %s", exc)
            return set()

    async def recorded_match(self, url: str) -> List[Dict[str, Any]]:
        """The most recent check of this link, or an empty list.

        Empty when the log is off or unreadable, which is the safe direction: a
        caller using this to avoid a model call will make the call rather than
        serve an answer it could not confirm.
        """
        if not self.settings.match_log_enabled or not url:
            return []
        try:
            return await run_in_threadpool(self.matches.latest_for_query_url, url)
        except Exception as exc:
            logger.warning("Could not look up an earlier check of %s: %s", url, exc)
            return []

    async def urls_for_image(self, image_id: str) -> List[Dict[str, Any]]:
        """Every link that resolved to one image, joined by image_id."""
        if not self.settings.url_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.urls.for_image, image_id)
        except Exception as exc:
            logger.warning("Could not read the URL records for image_id=%s: %s", image_id, exc)
            return []

    async def url_count(self, status: Optional[str] = None, image_id: Optional[str] = None) -> int:
        if not self.settings.url_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.urls.count, status, image_id)
        except Exception as exc:
            logger.warning("Could not count the URL records: %s", exc)
            return 0

    async def url_totals(self) -> Dict[str, Any]:
        empty = {
            "urls": 0, "indexed": 0, "failed": 0, "images": 0,
            "total_tokens": 0, "total_cost_usd": 0.0,
        }
        if not self.settings.url_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.urls.totals)
        except Exception as exc:
            logger.warning("Could not total the URL records: %s", exc)
            return empty

    # --- the match log ------------------------------------------------------

    async def record_match(self, query_image_id: str, query_url: str, candidates: List[Dict[str, Any]], threshold: float, primary_match_found: bool, ranked_by: str = "image", message: str = "", query_scene: Optional[SceneReport] = None, usage: Optional[UsageReport] = None, metadata: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """Log one match check: one row per candidate, sharing a `match_id`.

        `candidates` are already in rank order, each a dict of the fields this
        module needs -- image_id, url, score, the scene comparison and the
        candidate's own scene answers. Rank 0 is the winner whether or not it
        cleared the bar; `is_primary` is what records that it did.

        A check that returned nothing still writes one row, so an empty corpus
        or an over-tight filter leaves a trace rather than a gap.

        Returns the `match_id`, or None when logging is off or the write failed.
        Best effort throughout: the answer has already been computed by the time
        this runs, and a database that will not take a row is not a reason to
        withhold it.
        """
        if not self.settings.match_log_enabled:
            return None
        from app.core.match_record import match_id_for, row_key

        checked_at = sql_timestamp()
        match_id = match_id_for(query_image_id, checked_at, query_url)
        shared = {
            "match_id": match_id,
            "checked_at": checked_at,
            "query_image_id": query_image_id,
            "query_url": query_url,
            "query_scene": query_scene.scene if query_scene else None,
            "query_construction_state": query_scene.construction_state if query_scene else None,
            "threshold": threshold,
            "primary_match_found": primary_match_found,
            "verdict": "match" if primary_match_found else "no_match",
            "ranked_by": ranked_by,
            "total_candidates": len(candidates),
            "total_tokens": usage.total_tokens if usage else 0,
            "cost_usd": usage.cost_usd if usage else 0.0,
            "message": message,
            "metadata_json": json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
        }

        rows: List[Dict[str, Any]] = []
        for rank, candidate in enumerate(candidates or [{}]):
            comparison = candidate.get("comparison") or {}
            scene = candidate.get("scene") or {}
            ingest = candidate.get("ingest") or {}
            rows.append(
                {
                    **shared,
                    "match_row_id": row_key(match_id, rank),
                    "candidate_rank": rank,
                    # The top row is the primary only when one was found at all.
                    "is_primary": bool(primary_match_found and rank == 0),
                    "candidate_image_id": candidate.get("image_id"),
                    "candidate_url": candidate.get("url"),
                    "candidate_scene": scene.get("scene"),
                    "candidate_construction_state": scene.get("construction_state"),
                    "candidate_ingested_at": candidate.get("ingested_at") or ingest.get("ingested_at"),
                    "image_score": candidate.get("score"),
                    "scene_score": comparison.get("scene_score"),
                    "agreement": comparison.get("agreement"),
                    # Falls back to the image score, which is what the ranking
                    # used when there was no scene evidence to blend in.
                    "combined_score": comparison.get("combined_score", candidate.get("score")),
                    "matched_fields": comparison.get("matched_fields"),
                    "differing_fields": comparison.get("differing_fields"),
                }
            )

        try:
            await run_in_threadpool(self.matches.put_many, rows)
        except Exception as exc:
            logger.warning("Could not write the match record for %s: %s", query_image_id, exc)
            return None
        return match_id

    async def match_records(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        match_id: Optional[str] = None,
        candidate_image_id: Optional[str] = None,
        verdict: Optional[str] = None,
        primary_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """One page of the match log, filtered in SQL -- see `url_records`."""
        if not self.settings.match_log_enabled:
            return []
        try:
            return await run_in_threadpool(
                self.matches.all, limit, offset, match_id, candidate_image_id, verdict, primary_only
            )
        except Exception as exc:
            logger.warning("Could not read the match records: %s", exc)
            return []

    async def match_record_group(self, match_id: str) -> List[Dict[str, Any]]:
        """Every row of one check, in rank order."""
        if not self.settings.match_log_enabled:
            return []
        return await run_in_threadpool(self.matches.for_match, match_id)

    async def matches_for_image(self, image_id: str) -> List[Dict[str, Any]]:
        """Every check this ingested image was ever a candidate in."""
        if not self.settings.match_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.matches.for_candidate, image_id)
        except Exception as exc:
            logger.warning("Could not read the match records for image_id=%s: %s", image_id, exc)
            return []

    async def match_count(
        self,
        match_id: Optional[str] = None,
        candidate_image_id: Optional[str] = None,
        verdict: Optional[str] = None,
        primary_only: bool = False,
    ) -> int:
        if not self.settings.match_log_enabled:
            return 0
        try:
            return await run_in_threadpool(
                self.matches.count, match_id, candidate_image_id, verdict, primary_only
            )
        except Exception as exc:
            logger.warning("Could not count the match records: %s", exc)
            return 0

    async def match_totals(self) -> Dict[str, Any]:
        empty = {
            "rows": 0, "checks": 0, "matched": 0, "unmatched": 0,
            "candidates_considered": 0, "total_tokens": 0, "total_cost_usd": 0.0,
        }
        if not self.settings.match_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.matches.totals)
        except Exception as exc:
            logger.warning("Could not total the match records: %s", exc)
            return empty

    # --- matching / search --------------------------------------------------

    async def find_similar(self, image_bytes: bytes, mime_type: str, top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None, exclude_ids: Optional[List[str]] = None) -> List[SearchResultItem]:
        """Return the closest indexed images to the supplied image.

        `exclude_ids` drops named rows -- in practice, the query image itself
        when the caller has just indexed it. Identical bytes stored under some
        *other* id are left in and score 1.0; a perfect hit is the answer, not
        noise.
        """
        _, hits = await self.search_with_embedding(
            image_bytes, mime_type, top_k, filter_metadata, exclude_ids
        )
        return hits

    async def search_with_embedding(self, image_bytes: bytes, mime_type: str, top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None, exclude_ids: Optional[List[str]] = None) -> Tuple[List[float], List[SearchResultItem]]:
        """`find_similar`, and the query's own embedding alongside the hits.

        The vector is already computed here, and a caller that needs to compare
        the query against something the index does not hold would otherwise have
        to pay `embedContent` a second time for the same bytes. The batch check
        needs exactly that: every image in a run has to be compared against the
        others in the same run, and none of them is indexed.
        """
        exclude = set(exclude_ids or [])
        # Over-fetch so the exclusions cannot empty out the result set.
        fetch_k = top_k + len(exclude)
        query_embedding = await self.gemini.embed_image(
            image_bytes=image_bytes, mime_type=mime_type, task_type="RETRIEVAL_QUERY"
        )
        hits = await self._search(query_embedding, fetch_k, filter_metadata)
        kept = [hit for hit in hits if hit.image_id not in exclude]
        return query_embedding, kept[:top_k]

    async def search_by_image(self, image_bytes: bytes, mime_type: str = "image/jpeg", top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None) -> List[SearchResultItem]:
        return await self.find_similar(image_bytes, mime_type, top_k, filter_metadata)

    async def search_by_text(self, text: str, top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None) -> List[SearchResultItem]:
        query_embedding = await self.gemini.embed_text(text=text, task_type="RETRIEVAL_QUERY")
        return await self._search(query_embedding, top_k, filter_metadata)

    async def search_scenes(self, text: str, top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None) -> List[SearchResultItem]:
        """Search what the vision model *said* about each image, not the pixels.

        Text-against-image search works, but it is comparing two modalities.
        This compares text against text, so a query like "brick wall, no people"
        is matched against a description written in the same terms.

        Hits are reported under the image id they describe, not the scene
        vector's own id, so the result is interchangeable with an image search.
        """
        query_embedding = await self.gemini.embed_text(text=text, task_type="RETRIEVAL_QUERY")
        results = await run_in_threadpool(
            self.scenes.search,
            query_embedding=query_embedding,
            top_k=top_k,
            filter_metadata=filter_metadata,
        )
        return [
            SearchResultItem(
                image_id=(metadata or {}).get("parent_image_id") or doc_id.removesuffix(SCENE_ID_SUFFIX),
                score=score,
                metadata=metadata,
            )
            for doc_id, score, metadata in results
        ]

    async def _search(self, query_embedding: List[float], top_k: int, filter_metadata: Optional[Dict[str, Any]]) -> List[SearchResultItem]:
        results = await run_in_threadpool(
            self.store.search,
            query_embedding=query_embedding,
            top_k=top_k,
            filter_metadata=filter_metadata,
        )
        items = [
            SearchResultItem(image_id=doc_id, score=score, metadata=metadata)
            for doc_id, score, metadata in results
        ]
        return await self.attach_scenes(items)

    async def attach_scenes(self, items: List[SearchResultItem]) -> List[SearchResultItem]:
        """Join each hit back to its scene answers, by image_id.

        Two sources, merged rather than chosen between, because they are written
        from the same ingest and each covers for the other:

          * the **vector's own metadata**, already in hand -- no lookup at all,
            and the only source that survives the CSV being deleted or the index
            being read by a different deployment;
          * the **CSV row**, which is authoritative where it is richer (an
            untruncated summary) and is what a person opens and exports.

        Whichever has a value for a field wins; the CSV first where both do.
        """
        if not items:
            return items
        found: Dict[str, Dict[str, Any]] = {}
        if self.settings.scene_log_enabled:
            try:
                found = await run_in_threadpool(
                    self.records.get_many, [item.image_id for item in items]
                )
            except Exception as exc:
                logger.warning("Could not read scene records for the search hits: %s", exc)
        for item in items:
            item.scene = self._merge_scenes(
                scene_report_from_record(found.get(item.image_id)),
                self._scene_from_metadata(item.metadata),
            )
        return items

    @staticmethod
    def _merge_scenes(preferred: Optional[SceneReport], fallback: Optional[SceneReport]) -> Optional[SceneReport]:
        """Fill the gaps in one report from the other. Neither is discarded.

        Only absent values are filled -- a blank field on the preferred report,
        never a differing one -- so this cannot invent an answer, only recover
        one that a shorter record left out.
        """
        if preferred is None:
            return fallback
        if fallback is None:
            return preferred
        for name in SceneReport.model_fields:
            value = getattr(preferred, name)
            other = getattr(fallback, name, None)
            if name in ("indexed", "recorded"):
                # Facts about where the record was written, not about the image:
                # either source saying yes settles `indexed`, while `recorded`
                # means "there is a CSV row" and only the CSV row can attest it.
                if name == "indexed":
                    setattr(preferred, name, bool(value or other))
                continue
            if value in (None, "", [], {}) and other not in (None, "", [], {}):
                setattr(preferred, name, other)
        return preferred

    @staticmethod
    def _scene_from_metadata(metadata: Optional[Dict[str, Any]]) -> Optional[SceneReport]:
        """The scene answers as the vector itself records them.

        Complete from the release that started writing `scene_text`,
        `scene_vector_id` and `scene_indexed` onto the image vector; older
        vectors yield whatever they carried.
        """
        fields = scene_match.record_from_metadata(metadata)
        if fields is None:
            return None
        report = scene_report_from_record({**fields, "vision_model": (metadata or {}).get("scene_model")})
        if report is not None:
            # "Written to the CSV" is not something a vector can attest to.
            report.recorded = False
        return report

    # --- scene-aware matching ------------------------------------------------

    async def analyse(self, image_bytes: bytes, mime_type: str) -> Tuple[Optional[SceneReport], Usage]:
        """Run the vision probe on an image that is not being ingested.

        Used by /match to read the upload, so its answers can be compared with
        the answers already recorded for the candidates. Never raises: a match
        without scene evidence is still a match.
        """
        vision = self.vision
        if vision is None:
            return None, Usage(estimated=False)
        scene, _error, burned = await self._probe(vision, image_bytes, mime_type)
        if scene is None:
            # Nothing to compare against, but a probe that ran to the output cap
            # and was discarded is still on the bill.
            return None, costing.from_usage_metadata(burned)
        return scene_report_from_analysis(scene), costing.from_scene(scene)

    async def scene_similarity(self, scene_text: str, image_ids: List[str]) -> Tuple[Dict[str, float], Usage]:
        """Cosine between one description and the stored description of each id.

        One filtered query rather than one query per id: the scene namespace is
        searched with `parent_image_id $in [...]`, so every candidate that has
        a scene vector comes back scored in a single round trip.
        """
        if not image_ids or not scene_text:
            return {}, Usage(estimated=False)
        try:
            vector = await self.gemini.embed_text(text=scene_text, task_type="RETRIEVAL_QUERY")
            hits = await run_in_threadpool(
                self.scenes.search,
                query_embedding=vector,
                top_k=len(image_ids),
                filter_metadata={"parent_image_id": {"$in": list(image_ids)}},
            )
        except Exception as exc:
            logger.warning("Could not score the scene descriptions: %s", exc)
            return {}, Usage(estimated=False)

        scores: Dict[str, float] = {}
        for doc_id, score, metadata in hits:
            parent = (metadata or {}).get("parent_image_id") or doc_id.removesuffix(SCENE_ID_SUFFIX)
            scores[parent] = score
        return scores, Usage(scene_embed_tokens=costing.estimate_text_tokens(scene_text))

    async def compare_to_scene(self, query: SceneReport, items: List[SearchResultItem]) -> Tuple[List[Tuple[SearchResultItem, scene_match.SceneComparison]], Usage]:
        """Score each candidate against the query image's own scene answers.

        The candidates are whatever the image search returned -- the scene
        evidence re-ranks that list, it does not widen it. Widening would
        change what /match means, and the fraud thresholds are calibrated on
        image-to-image scores.
        """
        items = await self.attach_scenes(items)
        scores, usage = await self.scene_similarity(
            query.scene_text or "", [item.image_id for item in items]
        )
        query_fields = query.model_dump()
        weight = self.settings.match_scene_weight

        compared = []
        for item in items:
            candidate = item.scene.model_dump() if item.scene is not None else None
            comparison = scene_match.compare_fields(query_fields, candidate)
            comparison.image_score = item.score
            comparison.scene_score = scores.get(item.image_id)
            comparison.combined_score = scene_match.combined_score(item.score, comparison, weight)
            compared.append((item, comparison))

        compared.sort(key=lambda row: row[1].combined_score, reverse=True)
        return compared, usage

    # --- query-image persistence -------------------------------------------

    async def persist_query_image(self, image_bytes: bytes, mime_type: str, store_file: bool, index_vector: bool, metadata: Optional[Dict[str, Any]] = None) -> StoredImage:
        """Persist the image submitted to /match, per the caller's instructions.

        `store_file` gives the uploaded image a durable link; `index_vector`
        additionally adds it to the searchable corpus.
        """
        image_id = content_id(image_bytes)
        if index_vector:
            result = await self.ingest_image(
                image_bytes=image_bytes, mime_type=mime_type, image_id=image_id, metadata=metadata
            )
            indexed = result.status == "success"
            scene = result.scene if (result.scene and result.scene.status == "success") else None
            return StoredImage(
                image_id=image_id,
                stored=indexed,
                indexed=indexed,
                scene=scene,
                usage=_usage_from_report(result.usage),
            )

        if store_file:
            await run_in_threadpool(self.images.save, image_id, image_bytes, mime_type)
            return StoredImage(image_id=image_id, stored=True, indexed=False)

        return StoredImage(image_id=image_id, stored=False, indexed=False)

    # --- management ---------------------------------------------------------

    async def get_metadata(self, image_id: str) -> Optional[Dict[str, Any]]:
        return await run_in_threadpool(self.store.get, image_id)

    async def scene_record(self, image_id: str) -> Optional[Dict[str, Any]]:
        """The CSV row for one image, or None."""
        if not self.settings.scene_log_enabled:
            return None
        return await run_in_threadpool(self.records.get, image_id)

    async def scene_records(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        scene: Optional[str] = None,
        construction_state: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not self.settings.scene_log_enabled:
            return []
        return await run_in_threadpool(
            self.records.all, limit, offset, scene, construction_state
        )

    async def scene_record_count(
        self, scene: Optional[str] = None, construction_state: Optional[str] = None
    ) -> int:
        if not self.settings.scene_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.records.count, scene, construction_state)
        except Exception as exc:
            logger.warning("Could not count the scene records: %s", exc)
            return 0

    async def scene_subject_mix(self) -> List[Dict[str, Any]]:
        """The `primary_subject` histogram, counted in the database."""
        if not self.settings.scene_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.records.subject_mix)
        except Exception as exc:
            logger.warning("Could not read the subject mix: %s", exc)
            return []

    async def scene_usage_totals(self) -> Dict[str, int]:
        """The five billable token lines, summed in the database."""
        empty = {
            "vision_input_tokens": 0, "vision_output_tokens": 0,
            "vision_thought_tokens": 0, "image_embed_tokens": 0,
            "scene_embed_tokens": 0, "images": 0,
        }
        if not self.settings.scene_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.records.usage_totals)
        except Exception as exc:
            logger.warning("Could not total the scene usage: %s", exc)
            return empty

    async def scene_totals(self) -> Dict[str, Any]:
        """Tokens and dollars across everything ingested so far."""
        empty = {
            "images": 0, "total_tokens": 0, "total_cost_usd": 0.0,
            "avg_tokens_per_image": 0.0, "avg_cost_per_image_usd": 0.0,
        }
        if not self.settings.scene_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.records.totals)
        except Exception as exc:
            logger.warning("Could not total the scene records: %s", exc)
            return empty

    async def scene_csv(self) -> str:
        if not self.settings.scene_log_enabled:
            return ""
        return await run_in_threadpool(self.records.to_csv)

    async def delete(self, image_id: str) -> None:
        """Remove an image everywhere it is described.

        The match log is deliberately left alone: a check that ran, ran, and its
        row records what the corpus held *at the time*. Rewriting history to
        match the present is the opposite of what an audit log is for. A full
        `clear()` does wipe it, because that is a stated wipe.
        """
        await run_in_threadpool(self.store.delete, ids=[image_id])
        await self._delete_scene(image_id)
        await self._delete_record(image_id)
        await self._delete_urls(image_id)
        await run_in_threadpool(self.images.delete, image_id)

    async def _delete_urls(self, image_id: str) -> None:
        """Drop the URL rows that pointed at this image, so the log cannot lie."""
        if not self.settings.url_log_enabled:
            return
        try:
            await run_in_threadpool(self.urls.delete_by_image_id, image_id)
        except Exception as exc:
            logger.warning("Could not delete the URL records for image_id=%s: %s", image_id, exc)

    async def _delete_record(self, image_id: str) -> None:
        """Drop the CSV row alongside the vectors, so the two cannot drift."""
        if not self.settings.scene_log_enabled:
            return
        try:
            await run_in_threadpool(self.records.delete, image_id)
        except Exception as exc:
            logger.warning("Could not delete the scene record for image_id=%s: %s", image_id, exc)

    async def _delete_scene(self, image_id: str) -> None:
        """Drop the image's scene vector, so the two namespaces cannot drift.

        Best effort: the image vector is already gone by this point, and a
        stranded scene row is a smaller problem than a delete that half-failed.
        """
        try:
            await run_in_threadpool(self.scenes.delete, [scene_vector_id(image_id)])
        except Exception as exc:
            logger.warning("Could not delete the scene vector for image_id=%s: %s", image_id, exc)

    async def clear(self, delete_files: bool = False) -> Dict[str, int]:
        """Empty the index, and optionally the file store with it.

        The two are separable on purpose: the vectors are derived data and can
        be rebuilt by re-ingesting, but the image files may be the only copy
        anyone has. `delete_files` therefore defaults off at every layer above
        this one.
        """
        counted = await self.count()
        scene_counted = await self.scene_count()
        await run_in_threadpool(self.store.clear)
        try:
            await run_in_threadpool(self.scenes.clear)
        except Exception as exc:
            logger.warning("Could not clear the scene namespace: %s", exc)
            scene_counted = 0
        records_counted = await self._clear_records()
        urls_counted = await self._clear_urls()
        matches_counted = await self._clear_matches()
        deleted_files = await run_in_threadpool(self.images.clear) if delete_files else 0
        logger.warning(
            "Cleared the database: %d embeddings, %d scene embeddings, %d scene records, "
            "%d URL records, %d match records, %d files",
            counted, scene_counted, records_counted, urls_counted, matches_counted, deleted_files,
        )
        return {
            "deleted_embeddings": counted,
            "deleted_scene_embeddings": scene_counted,
            "deleted_scene_records": records_counted,
            "deleted_url_records": urls_counted,
            "deleted_match_records": matches_counted,
            "deleted_files": deleted_files,
        }

    async def _clear_matches(self) -> int:
        if not self.settings.match_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.matches.clear)
        except Exception as exc:
            logger.warning("Could not clear the match records: %s", exc)
            return 0

    async def _clear_records(self) -> int:
        if not self.settings.scene_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.records.clear)
        except Exception as exc:
            logger.warning("Could not clear the scene records: %s", exc)
            return 0

    async def _clear_urls(self) -> int:
        if not self.settings.url_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.urls.clear)
        except Exception as exc:
            logger.warning("Could not clear the URL records: %s", exc)
            return 0

    async def exists(self, image_id: str) -> bool:
        return await run_in_threadpool(self.store.exists, image_id)

    async def file_exists(self, image_id: str) -> bool:
        return await run_in_threadpool(self.images.exists, image_id)

    async def file_path(self, image_id: str):
        return await run_in_threadpool(self.images.path_for, image_id)

    async def save_file(self, image_id: str, image_bytes: bytes, mime_type: str) -> Optional[str]:
        """Keep a local copy of some bytes. The filename, or None if it failed.

        `ingest_image` already writes a copy when it is asked to, so this is for
        the caller that wants the copy on a different schedule from the vector:
        the batch check saves as soon as the download succeeds, because the disk
        write has nothing to do with the search ordering and an image that was
        fetched should survive a model call that then fell over.

        A failed write is a warning, not an error, for the same reason the logs
        are: the copy is a convenience and the source URL is the real one.
        """
        try:
            return await run_in_threadpool(self.images.save, image_id, image_bytes, mime_type)
        except Exception as exc:
            logger.warning("Could not keep a local copy of %s: %s", image_id, exc)
            return None

    async def count(self) -> int:
        return await run_in_threadpool(self.store.count)

    async def corpus_size(self) -> Optional[int]:
        """`count`, but None instead of raising when the index will not say.

        Used to decide whether a recorded answer is still current. None is the
        honest "could not confirm", and every caller treats it as a reason to do
        the work rather than to serve something unverified -- so an index that is
        rate-limited or unreachable costs freshness, never correctness.
        """
        try:
            return await run_in_threadpool(self.store.count)
        except Exception as exc:
            logger.warning("Could not read the corpus size: %s", exc)
            return None

    async def scene_count(self) -> int:
        """Scene vectors held. 0 rather than an error if the namespace is absent."""
        try:
            return await run_in_threadpool(self.scenes.count)
        except Exception as exc:
            logger.warning("Could not count the scene namespace: %s", exc)
            return 0


def get_embedding_service() -> EmbeddingService:
    return EmbeddingService()
